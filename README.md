# AWS Bedrock Guardrails Issue Report

Bedrock Guardrails 정책이 Converse API Tool Use(ReAct 패턴)와 함께 사용될 때 발생하는 이슈 재현 스크립트.

## 이슈 요약

| # | 이슈                       | API | 영향 |
|---|--------------------------|-----|------|
| 1 | 정보 마스킹 → Tool Call 무한 루프 | Inline Guardrail (Converse API) | 에이전트 응답 불가, 내부 루프           |
| 2-A | 파일명 숫자열 오탐               | ApplyGuardrail API | 파일 참조 불가                    |
| 2-B | Tool Call 파라미터 내 PII 마스킹 | Inline Guardrail (Converse API) | NAME/PHONE/ADDRESS → 파라미터 왜곡 |

## 사전 요구사항

- Python 3.12+
- AWS 자격증명 (Bedrock 접근 권한)
- PII ANONYMIZE 정책이 설정된 Bedrock Guardrail

## 설치

```bash
pip install -r requirements.txt
```

## 환경변수

```bash
# 필수
export AWS_ACCESS_KEY_ID="..."
export AWS_SECRET_ACCESS_KEY="..."
export GUARDRAIL_ID="your-guardrail-id"         # 또는 BEDROCK_GUARDRAILS_ID

# 선택 (기본값 있음)
export GUARDRAIL_VERSION="DRAFT"                 # 기본: DRAFT
export AWS_REGION="ap-northeast-2"               # 기본: ap-northeast-2
export MODEL_ID="global.anthropic.claude-sonnet-4-6"  # 기본값
```

`.env` 파일을 스크립트 상위 디렉터리에 두면 자동 로드됩니다.

## 실행

```bash
python aws_guardrail_issue_report.py
```

## 파일 구조

```
aws-guardrail-issue/
├── README.md                        # 이 파일
├── requirements.txt                 # Python 의존성
├── AWS_GUARDRAIL_ISSUE.md           # 이슈 상세 문서 (AWS 지원 티켓용)
└── aws_guardrail_issue_report.py    # 재현 스크립트 (langchain-aws 기반)
```

## 스택

프로덕션 환경과 동일한 스택으로 재현:

- `langchain-aws` — `ChatBedrockConverse` + `bind_tools()` + `.astream()`
- `boto3` — ApplyGuardrail API 호출 (langchain 미지원)
- Converse API `guardrailConfig` — Inline Guardrail 적용
