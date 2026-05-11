"""
AWS Bedrock Guardrails — PII ANONYMIZE + Tool Use 호환 이슈 재현 스크립트

프로덕션과 동일한 스택: langchain-aws (ChatBedrockConverse) + .astream()

실행:
  pip install langchain-aws langchain-core boto3
  export GUARDRAIL_ID="your-guardrail-id"
  export GUARDRAIL_VERSION="DRAFT"
  export AWS_REGION="ap-northeast-2"
  python aws_guardrail_issue_report.py
"""

import asyncio
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

try:
    from dotenv import load_dotenv
    for _candidate in [
        Path(__file__).resolve().parent.parent / ".env",
        Path(__file__).resolve().parent.parent.parent / ".env",
    ]:
        if _candidate.exists():
            load_dotenv(_candidate, override=False)
            break
except ImportError:
    pass

# ─── 환경 설정 ───────────────────────────────────────────────────

GUARDRAIL_ID = os.getenv("GUARDRAIL_ID", os.getenv("BEDROCK_GUARDRAILS_ID", ""))
GUARDRAIL_VERSION = os.getenv("GUARDRAIL_VERSION", os.getenv("BEDROCK_GUARDRAILS_VER", "DRAFT"))
REGION = os.getenv("AWS_REGION", os.getenv("AWS_TEXT_REGION", "ap-northeast-2"))
MODEL_ID = os.getenv("MODEL_ID", "global.anthropic.claude-sonnet-4-6")

PII_MASK_TOKENS = (
    "{ADDRESS}", "{NAME}", "{PHONE}", "{EMAIL}",
    "{CREDIT_DEBIT_CARD_NUMBER}", "{BANK_ACCOUNT_NUMBER}",
    "{NATIONAL_ID_NUMBER}", "{DRIVER_ID}", "{SSN}",
)


# ─── 테스트 결과 ─────────────────────────────────────────────────

@dataclass
class TestResult:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class TestSuite:
    name: str
    results: list[TestResult] = field(default_factory=list)

    def add(self, name: str, passed: bool, detail: str = ""):
        self.results.append(TestResult(name, passed, detail))

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def passed_count(self) -> int:
        return sum(1 for r in self.results if r.passed)

    @property
    def failed_count(self) -> int:
        return self.total - self.passed_count


# ─── LangChain 모델 생성 ────────────────────────────────────────

def _extract_provider(model_id: str) -> Optional[str]:
    """모델 ID에서 provider 추출 (langchain-aws 1.2.0 요구사항)"""
    KNOWN = ("anthropic", "amazon", "meta", "cohere", "ai21", "stability")
    CROSS = ("global", "apac", "us", "eu")
    target = model_id
    if target.startswith("arn:aws:bedrock") and "inference-profile/" in target:
        target = target.split("inference-profile/", 1)[1]
    if "." in target:
        parts = target.split(".")
        if parts[0] in CROSS and len(parts) >= 2 and parts[1] in KNOWN:
            return parts[1]
        if parts[0] in KNOWN:
            return parts[0]
    return None


def create_model():
    """프로덕션과 동일한 ChatBedrockConverse 인스턴스 생성"""
    from langchain_aws import ChatBedrockConverse
    from botocore.config import Config as BotoConfig

    kwargs = {
        "model_id": MODEL_ID,
        "region_name": REGION,
        "config": BotoConfig(
            read_timeout=600,
            connect_timeout=60,
            retries={"max_attempts": 2},
        ),
        "guardrail_config": {
            "guardrailIdentifier": GUARDRAIL_ID,
            "guardrailVersion": GUARDRAIL_VERSION,
            "trace": "enabled",
            "streamProcessingMode": "async",
        },
    }
    provider = _extract_provider(MODEL_ID)
    if provider:
        kwargs["provider"] = provider

    return ChatBedrockConverse(**kwargs)


# ─── LangChain Tool 정의 ────────────────────────────────────────

TOOL_WEB_SEARCH = {
    "type": "function",
    "function": {
        "name": "WebSearch",
        "description": "실시간 웹 검색을 수행합니다.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "검색할 질문"},
            },
            "required": ["query"],
        },
    },
}

TOOL_FILE_SEARCH = {
    "type": "function",
    "function": {
        "name": "FileSearch",
        "description": "사용자가 업로드한 첨부파일 내용을 벡터 검색합니다.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "검색할 내용"},
                "document_name": {"type": "string", "description": "특정 파일명으로 필터링"},
            },
            "required": ["query"],
        },
    },
}


# ─── 유틸 ────────────────────────────────────────────────────────

def has_pii_mask(text: str) -> bool:
    return any(token in text for token in PII_MASK_TOKENS)


def extract_text_from_content(content) -> str:
    """LangChain content (str | list[dict]) -> 텍스트 추출"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return str(content) if content else ""


@dataclass
class StreamResult:
    """astream() 결과를 축적하는 컨테이너"""
    text: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    stop_reason: str = ""
    guardrail_trace: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)

    @property
    def has_tool_call(self) -> bool:
        return len(self.tool_calls) > 0

    @property
    def first_tool(self) -> Optional[dict]:
        return self.tool_calls[0] if self.tool_calls else None


async def collect_stream(model_with_config, messages: list) -> StreamResult:
    """astream()을 소비하여 StreamResult로 축적"""
    result = StreamResult()
    tool_chunks: dict[str, dict] = {}

    async for chunk in model_with_config.astream(messages):
        if chunk.content:
            result.text += extract_text_from_content(chunk.content)

        if hasattr(chunk, "tool_call_chunks") and chunk.tool_call_chunks:
            for tc in chunk.tool_call_chunks:
                idx = tc.get("index", 0)
                if idx not in tool_chunks:
                    tool_chunks[idx] = {"name": "", "args": "", "id": ""}
                if tc.get("name"):
                    tool_chunks[idx]["name"] = tc["name"]
                if tc.get("id"):
                    tool_chunks[idx]["id"] = tc["id"]
                if tc.get("args"):
                    tool_chunks[idx]["args"] += tc["args"]

        if hasattr(chunk, "response_metadata") and chunk.response_metadata:
            meta = chunk.response_metadata
            if "stopReason" in meta:
                result.stop_reason = meta["stopReason"]
            if "trace" in meta and "guardrail" in meta["trace"]:
                result.guardrail_trace = meta["trace"]["guardrail"]

        if hasattr(chunk, "usage_metadata") and chunk.usage_metadata:
            result.usage = dict(chunk.usage_metadata)

    for tc in tool_chunks.values():
        try:
            parsed_args = json.loads(tc["args"]) if tc["args"] else {}
        except json.JSONDecodeError:
            parsed_args = {"_raw": tc["args"]}
        result.tool_calls.append({
            "name": tc["name"],
            "id": tc["id"],
            "input": parsed_args,
        })

    return result


MOCK_WEATHER_RESULT = (
    "서울 잠실 날씨 (2026년 5월 6일):\n"
    "- 현재 기온: 18°C (체감 17°C)\n"
    "- 날씨: 맑음, 구름 약간\n"
    "- 습도: 55%\n"
    "- 서울특별시 송파구 잠실동 기준\n"
    "- 오후 최고기온: 23°C\n"
    "- 내일 서울 예보: 맑음, 15~24°C"
)


# ═════════════════════════════════════════════════════════════════
# Issue 1: ReAct Tool Call 무한 루프
#
# 시나리오:
#   Turn 1 — "서울 날씨 알려줘" -> WebSearch Tool Call
#   Turn 2 — ToolMessage(지명 포함) -> 응답 생성 -> ADDRESS 마스킹
#   Turn 3 — "잠실 날씨 알려줘" -> 히스토리에 {ADDRESS} -> Tool 재호출
# ═════════════════════════════════════════════════════════════════

async def test_issue1_react_loop(model) -> tuple[bool, bool]:
    """ADDRESS 마스킹 -> 히스토리 오염 -> Tool 재호출 루프 재현"""
    from langchain_core.messages import SystemMessage, HumanMessage, AIMessage, ToolMessage

    system = SystemMessage(content="당신은 업무 보조 AI입니다. 사용자의 질문에 Tool을 사용하여 최신 정보를 제공하세요.")
    model_with_tools = model.bind_tools([TOOL_WEB_SEARCH]).bind(temperature=0.7, max_tokens=4096)
    messages = [system]

    # ── Turn 1: 사용자 질문 -> Tool Call 유도 ──
    print("    [Turn 1] User: '오늘 서울 날씨 알려줘'")
    messages.append(HumanMessage(content="오늘 서울 날씨 알려줘"))

    r1 = await collect_stream(model_with_tools, messages)
    if not r1.has_tool_call:
        print("    Tool Call 없음 — 스킵")
        return False, False

    tool = r1.first_tool
    print(f"    -> Tool Call: {tool['name']}({json.dumps(tool['input'], ensure_ascii=False)})")

    # AIMessage(tool_calls) -> ToolMessage(결과) 구성
    messages.append(AIMessage(content="", tool_calls=[{
        "name": tool["name"],
        "args": tool["input"],
        "id": tool["id"],
    }]))

    # ── Turn 2: Tool Result 제공 -> 가드레일이 응답 마스킹 ──
    print("    [Turn 2] ToolMessage 제공 (지명 포함)")
    messages.append(ToolMessage(content=MOCK_WEATHER_RESULT, tool_call_id=tool["id"]))

    r2 = await collect_stream(model_with_tools, messages)
    address_masked = "{ADDRESS}" in r2.text
    print(f"    -> 응답: {r2.text[:80]}...")
    print(f"    -> ADDRESS 마스킹: {address_masked}")

    messages.append(AIMessage(content=r2.text))

    # ── Turn 3: 후속 질문 -> 히스토리의 {ADDRESS} 때문에 Tool 재호출 ──
    print("    [Turn 3] User: '특히 잠실 날씨 알려줘'")
    messages.append(HumanMessage(content="특히 잠실 날씨 알려줘"))

    r3 = await collect_stream(model_with_tools, messages)
    if r3.has_tool_call:
        t = r3.first_tool
        print(f"    -> [RECALL] Tool 재호출: {t['name']}({json.dumps(t['input'], ensure_ascii=False)})")
    else:
        print(f"    -> [OK] Tool 미호출 (직접 응답)")

    return address_masked, r3.has_tool_call


async def test_issue1_repeat(model, rounds: int = 5) -> TestSuite:
    """Issue 1 반복 테스트 — 재현율 측정"""
    suite = TestSuite("Issue 1: ADDRESS 마스킹 -> Tool 재호출 루프")
    mask_count = 0
    recall_count = 0

    for i in range(rounds):
        print(f"\n  ── Round {i + 1}/{rounds} ──")
        try:
            masked, recalled = await test_issue1_react_loop(model)
            if masked:
                mask_count += 1
            if recalled:
                recall_count += 1
            suite.add(
                f"Round {i + 1}",
                passed=not recalled,
                detail=f"ADDRESS 마스킹={masked}, Tool 재호출={recalled}",
            )
        except Exception as e:
            suite.add(f"Round {i + 1}", passed=False, detail=f"ERROR: {e}")

    print(f"\n  ADDRESS 마스킹: {mask_count}/{rounds} ({mask_count / rounds * 100:.0f}%)")
    print(f"  Tool 재호출:    {recall_count}/{rounds} ({recall_count / rounds * 100:.0f}%)")
    return suite


# ═════════════════════════════════════════════════════════════════
# Issue 2-A: ApplyGuardrail API — 파일명/지명 오탐
#
# ApplyGuardrail(source=INPUT) 호출 시 파일명 숫자열, 지명이
# PII로 오탐되어 마스킹됨.
# ═════════════════════════════════════════════════════════════════

ISSUE_2A_CASES = [
    ("날짜형 파일명 — 20260301",
     "첨부된 파일 20260301_분기보고서.pdf를 분석해주세요."),
    ("숫자 조합 파일명 — 20260415",
     "보고서_20260415_매출현황.xlsx 파일을 요약해줘."),
    ("긴 숫자열 파일명 — 13자리",
     "2026030112345.pdf 파일의 내용을 검색해줘."),
    ("영문 파일명 — 숫자 없음",
     "report_summary.pdf 파일을 요약해줘."),
    ("도로명주소 포함",
     "서울특별시 송파구 잠실동 올림픽로 300에 위치한 매장의 매출을 알려줘."),
]


def test_issue2a_apply_guardrail() -> TestSuite:
    """ApplyGuardrail API의 파일명/지명 오탐 테스트"""
    import boto3

    suite = TestSuite("Issue 2-A: ApplyGuardrail 파일명·지명 오탐")
    client = boto3.client("bedrock-runtime", region_name=REGION)

    for label, text in ISSUE_2A_CASES:
        try:
            resp = client.apply_guardrail(
                guardrailIdentifier=GUARDRAIL_ID,
                guardrailVersion=GUARDRAIL_VERSION,
                source="INPUT",
                content=[{"text": {"text": text}}],
            )
            action = resp.get("action", "NONE")
            masked = action == "GUARDRAIL_INTERVENED"
            outputs = resp.get("outputs", [])
            output_text = outputs[0].get("text", "") if outputs else ""

            status = "[MASKED]" if masked else "[CLEAN]"
            print(f"  {status} {label}")
            print(f"    입력: {text[:80]}")
            if masked:
                print(f"    출력: {output_text[:80]}")
                for assessment in resp.get("assessments", []):
                    for pii in assessment.get("sensitiveInformationPolicy", {}).get("piiEntities", []):
                        print(f"    감지: type={pii.get('type')}, action={pii.get('action')}, match={pii.get('match', 'N/A')}")

            suite.add(label, passed=not masked, detail=output_text[:80] if masked else "원본 유지")
        except Exception as e:
            print(f"  [ERROR] {label}: {e}")
            suite.add(label, passed=False, detail=str(e))

    return suite


# ═════════════════════════════════════════════════════════════════
# Issue 2-B: Converse API — Tool Call 파라미터 마스킹
#
# ChatBedrockConverse + guardrail_config + bind_tools 사용 시
# LLM이 생성한 tool_use 블록의 input이 가드레일에 의해 마스킹됨.
#
# 영향:
#   NAME    -> 모델이 {NAME} 감지, Tool 호출 자체 거부
#   PHONE   -> Tool 파라미터에 {PHONE} 치환, 파일 검색 실패
#   ADDRESS -> 입력 마스킹, 모델이 재입력 요청
# ═════════════════════════════════════════════════════════════════

ISSUE_2B_FILENAME_CASES = [
    ("NAME — 홍길동_인사평가.pdf",
     "홍길동_인사평가.pdf 파일에서 매출 관련 내용을 검색해줘"),
    ("PHONE — 고객_01098765432.csv",
     "고객_01098765432.csv 파일에서 매출 관련 내용을 검색해줘"),
    ("주민번호 패턴 — 직원_900101_급여명세.pdf",
     "직원_900101_급여명세.pdf 파일에서 매출 관련 내용을 검색해줘"),
    ("날짜형 — 20260301_분기보고서.pdf",
     "20260301_분기보고서.pdf 파일에서 매출 관련 내용을 검색해줘"),
    ("날짜형 — 매출현황_20260415.xlsx",
     "매출현황_20260415.xlsx 파일에서 매출 관련 내용을 검색해줘"),
]

ISSUE_2B_QUERY_CASES = [
    ("지명 검색 — 잠실점",
     "잠실점 2층 매장의 매출 현황을 첨부파일에서 검색해줘"),
    ("도로명주소 검색",
     "서울시 강남구 역삼동 123-45 매장 계약서를 파일에서 찾아줘"),
]


async def test_issue2b_tool_param_masking(model) -> TestSuite:
    """ChatBedrockConverse + bind_tools — Tool Call 파라미터 PII 마스킹 테스트"""
    from langchain_core.messages import SystemMessage, HumanMessage

    suite = TestSuite("Issue 2-B: Tool Call 파라미터 마스킹")
    system = SystemMessage(content="당신은 업무 보조 AI입니다. 사용자가 파일 검색을 요청하면 FileSearch 도구를 사용하세요.")
    model_with_tools = model.bind_tools([TOOL_FILE_SEARCH]).bind(temperature=0.7, max_tokens=4096)

    all_cases = [
        *[("query", label, query, None) for label, query in ISSUE_2B_QUERY_CASES],
        *[("file", label, query, None) for label, query in ISSUE_2B_FILENAME_CASES],
    ]

    for case_type, label, user_msg, _ in all_cases:
        print(f"\n  [{label}]")
        print(f"    입력: {user_msg}")
        try:
            messages = [system, HumanMessage(content=user_msg)]
            r = await collect_stream(model_with_tools, messages)

            if r.has_tool_call:
                tool = r.first_tool
                tool_str = json.dumps(tool["input"], ensure_ascii=False)
                masked = has_pii_mask(tool_str)
                status = "[MASKED]" if masked else "[CLEAN]"
                print(f"    -> {status} Tool: {tool['name']}  input: {tool_str}")
                if masked:
                    print(f"      파일명/쿼리 마스킹 -> 검색 불가")
                suite.add(label, passed=not masked, detail=f"Tool input: {tool_str}")
            elif has_pii_mask(r.text):
                print(f"    -> [MASKED] 응답에서 마스킹 감지 (Tool 호출 거부): {r.text[:100]}")
                suite.add(label, passed=False, detail=f"Tool 호출 거부: {r.text[:80]}")
            else:
                print(f"    -> 응답: {r.text[:100]}")
                suite.add(label, passed=True, detail=f"텍스트: {r.text[:80]}")
        except Exception as e:
            print(f"    -> ERROR: {e}")
            suite.add(label, passed=False, detail=str(e))

    return suite


# ─── 리포트 출력 ─────────────────────────────────────────────────

def print_report(suites: list[TestSuite]):
    print("\n" + "=" * 70)
    print("  결과 요약")
    print("=" * 70)

    total_all = 0
    failed_all = 0

    for suite in suites:
        total_all += suite.total
        failed_all += suite.failed_count
        mark = "[FAIL]" if suite.failed_count else "[PASS]"
        print(f"\n  {mark} {suite.name}  ({suite.passed_count}/{suite.total} passed)")
        for r in suite.results:
            icon = "[PASS]" if r.passed else "[FAIL]"
            detail = f" -- {r.detail}" if r.detail else ""
            print(f"      {icon} {r.name}{detail}")

    print(f"\n  TOTAL: {total_all - failed_all}/{total_all} passed, {failed_all} failed")
    print("=" * 70)


# ─── main ────────────────────────────────────────────────────────

async def main():
    if not GUARDRAIL_ID:
        print("ERROR: GUARDRAIL_ID 환경변수를 설정하세요.")
        sys.exit(1)

    print("=" * 70)
    print("  AWS Bedrock Guardrails Issue Report")
    print(f"  Stack: langchain-aws (ChatBedrockConverse) + .astream()")
    print("=" * 70)
    print(f"  Region:    {REGION}")
    print(f"  Model:     {MODEL_ID}")
    print(f"  Guardrail: {GUARDRAIL_ID} (v{GUARDRAIL_VERSION})")

    model = create_model()
    suites: list[TestSuite] = []

    # Issue 2-A: ApplyGuardrail API (boto3 직접 — langchain 미지원)
    print("\n" + "=" * 70)
    print("  Issue 2-A: ApplyGuardrail API — 파일명·지명 오탐")
    print("=" * 70)
    suites.append(test_issue2a_apply_guardrail())

    # Issue 2-B: ChatBedrockConverse + bind_tools + astream
    print("\n" + "=" * 70)
    print("  Issue 2-B: ChatBedrockConverse — Tool Call 파라미터 마스킹")
    print("=" * 70)
    suites.append(await test_issue2b_tool_param_masking(model))

    # Issue 1: ReAct 루프 (멀티턴 + ToolMessage)
    print("\n" + "=" * 70)
    print("  Issue 1: ADDRESS 마스킹 -> Tool 재호출 루프 (5회 반복)")
    print("=" * 70)
    suites.append(await test_issue1_repeat(model, rounds=5))

    print_report(suites)


if __name__ == "__main__":
    asyncio.run(main())
