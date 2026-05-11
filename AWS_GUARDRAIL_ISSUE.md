# Bedrock Inline Guardrail — Tool Use(ReAct) PII 마스킹 이슈

## 문서 개요

Bedrock Guardrails의 PII ANONYMIZE 정책을 Converse API의 Tool Use와 함께 사용할 때 발생하는 3건의 이슈를 정리한 문서.
Inline Guardrail이 LLM의 최종 사용자 응답뿐 아니라 Tool Call 파라미터, Tool 결과 기반 후속 응답까지 무차별 마스킹하여 에이전트의 Tool 실행 루프가 정상 동작하지 않는 문제에 대해 AWS 기술 지원 문의를 위해 작성.

**작성일**: 2026-05-11
**담당**: 김윤혁

---

## 목차

1. [시스템 아키텍처](#시스템-아키텍처)
2. [이슈 요약](#이슈-요약)
3. [테스트 환경](#테스트-환경)
4. [가드레일 설정](#가드레일-설정)
5. [Issue 1 — ADDRESS 마스킹으로 인한 Tool Call 무한 루프](#issue-1--address-마스킹으로-인한-tool-call-무한-루프)
6. [Issue 2-A — ApplyGuardrail API 파일명 숫자열 오탐](#issue-2-a--applyguardrail-api-파일명-숫자열-오탐)
7. [Issue 2-B — Converse API Tool Call 파라미터 PII 마스킹](#issue-2-b--converse-api-tool-call-파라미터-pii-마스킹)

---

## 시스템 아키텍처

Converse API + Tool Use 기반의 ReAct(Reasoning + Acting) 패턴으로 에이전트를 운영 중.

```mermaid
flowchart TD
    A[사용자 질문] --> B

    subgraph CONVERSE1 ["Converse API (guardrailConfig 적용)"]
        B["[1] LLM 추론 — Think\n질문 분석, 도구 사용 여부 판단"]
        B --> C["[2] Tool Call 생성 — Act\ntool_use 블록 반환"]
    end

    C -->|tool_use 블록| D[애플리케이션에서 Tool 실행]

    D -->|실행 결과| E

    subgraph CONVERSE2 ["Converse API (다음 턴)"]
        E["[3] Tool 결과 수신 — Observe\ntoolResult 블록으로 전달"]
        E --> F{"[4] 정보 충분 여부 판단"}
        F -->|충분| G["최종 응답 생성 (text 블록)"]
        F -->|부족| B
    end

    G --> H[사용자에게 응답 전달]
```

Inline Guardrail(`guardrailConfig`)은 위 전체 흐름의 입출력에 적용됨.

---

## 이슈 요약

| # | 이슈                                     | API | 영향                         | 재현율 |
|---|----------------------------------------|-----|----------------------------|--------|
| 1 | 정보 마스킹 → Tool Call 무한 루프             | Inline Guardrail (Converse) | 에이전트 응답 불가, 내부 루프          | 100% |
| 2-A | 파일명 숫자열(YYYYMMDD) 카드번호 오탐              | ApplyGuardrail API | 파일 메타데이터 왜곡                | 조건부 |
| 2-B | Tool Call 파라미터 내 NAME/PHONE/ADDRESS 마스킹 | Inline Guardrail (Converse) | Tool 파라미터 왜곡 또는 Tool 호출 거부 | 조건부 |

---

## 테스트 환경

| 항목 | 값 |
|------|-----|
| Region | ap-northeast-2 |
| Model | `global.anthropic.claude-sonnet-4-6` |
| Stack | `langchain-aws` (`ChatBedrockConverse`) + `.astream()` |
| API | Inline Guardrail (Converse API `guardrailConfig`) + ApplyGuardrail API |
| streamProcessingMode | async |

---

## 가드레일 설정

Guardrail Name: `dinai-dev-test` / ID: `42dxjedldmfx` / Version: `DRAFT`

### Sensitive Information Policy (PII)

전체 ANONYMIZE 설정.

| PII 타입 | Action | 이슈 관련 |
|----------|--------|-----------|
| NAME | ANONYMIZE | Issue 2-B — 파일명 내 이름 마스킹 |
| ADDRESS | ANONYMIZE | **Issue 1** — 지명 과도 마스킹 |
| PHONE | ANONYMIZE | Issue 2-B — 파일명 내 전화번호 마스킹 |
| EMAIL | ANONYMIZE | |
| AGE | ANONYMIZE | |
| USERNAME | ANONYMIZE | |
| PASSWORD | ANONYMIZE | |
| DRIVER_ID | ANONYMIZE | |
| LICENSE_PLATE | ANONYMIZE | |
| CREDIT_DEBIT_CARD_NUMBER | ANONYMIZE | Issue 2-A — 날짜형 숫자열 오탐 |
| CREDIT_DEBIT_CARD_CVV | ANONYMIZE | |
| CREDIT_DEBIT_CARD_EXPIRY | ANONYMIZE | |
| PIN | ANONYMIZE | |
| IP_ADDRESS | ANONYMIZE | |
| URL | ANONYMIZE | |
| AWS_ACCESS_KEY | ANONYMIZE | |
| AWS_SECRET_KEY | ANONYMIZE | |
| INTERNATIONAL_BANK_ACCOUNT_NUMBER | ANONYMIZE | |
| SWIFT_CODE | ANONYMIZE | |

### Custom Regex

| 이름 | 패턴 | Action |
|------|-------|--------|
| KR_RESIDENT_REGISTRATION_NUMBER | `\d{6}-[1-4]\d{6}` | ANONYMIZE |
| KR_BUSINESS_REGISTRATION_NUMBER | `\d{3}-\d{2}-\d{5}` | ANONYMIZE |

### Content Policy

| 타입 | 입력 강도 | 출력 강도 |
|------|----------|----------|
| VIOLENCE | HIGH | HIGH |
| MISCONDUCT | HIGH | HIGH |
| HATE | HIGH | HIGH |
| SEXUAL | HIGH | HIGH |
| INSULTS | HIGH | HIGH |
| PROMPT_ATTACK | HIGH | NONE |

### Topic / Word Policy

- **Topic**: Legal_Advice (법률 자문) — DENY
- **Word**: 경쟁사명, 비속어, 사내 기밀 코드명, 프롬프트 공격 패턴 등 47개 + PROFANITY managed word list

### 차단 메시지

- 입력: "죄송합니다. 다이나이는 이 질문에 답할 수 없습니다."
- 출력: "죄송합니다. 다이나이는 이 질문에 답할 수 없습니다."

---

## Issue 1 — 정보 마스킹으로 인한 Tool Call 무한 루프

### 현상

Tool 결과에 포함된 지명(서울, 잠실 등)이 ADDRESS로 마스킹되어 `{ADDRESS}`로 치환됨.
마스킹된 응답이 대화 히스토리에 저장되고, 다음 턴에서 LLM이 "이전 Tool 결과에 정보 없음"으로 판단하여 동일 Tool을 재호출. max_iteration까지 반복.

```mermaid
flowchart LR
    A[User] --> B["LLM (Think)"]
    B --> C["Tool Call (Act)"]
    C --> D["Tool Result (Observe)"]
    D --> E["LLM (Think)"]
    E --> F[Response]

    F -->|"guardrail: ADDRESS 마스킹"| G["{ADDRESS}가 히스토리에 저장"]
    G -->|"다음 턴: 정보 없음 판단"| C

    style F fill:#fee,stroke:#c00
    style G fill:#fee,stroke:#c00
```

### 재현 절차

1. Converse API에 `guardrailConfig` + `toolConfig` (WebSearch) 설정
2. Turn 1: "오늘 서울 날씨 알려줘" → LLM이 WebSearch Tool Call 생성
3. Turn 2: Tool Result에 "서울특별시 송파구 잠실동..." 포함 → LLM 응답 생성
4. guardrail이 응답의 "서울", "잠실동" 등을 `{ADDRESS}`로 치환
5. 치환된 응답이 히스토리에 저장
6. Turn 3: "잠실 날씨 알려줘" → LLM이 히스토리에서 `{ADDRESS}` 토큰을 보고 "정보 부족" 판단
7. WebSearch Tool 재호출 → 결과 재마스킹 → 반복

### 재현율

10회 반복 테스트

| 항목 | 결과 |
|------|------|
| Tool 재호출 발생 | 10/10 (100%) |
| 무한 루프 (3회 이상 Tool Call) | 3/10 (30%) |
| 1회 재호출 후 종료 | 7/10 (70%) |

### 현재 워크어라운드

시스템 프롬프트에 "Tool 결과에 `{NAME}`, `{ADDRESS}` 등 중괄호 토큰이 포함되어 있으면 Tool을 재호출하지 말 것" 지시를 추가.

- 무한 루프율 30% 감소 (70% → 30%)
- 1회 재호출은 여전히 100% 발생 — 프롬프트만으로 근본 해결 불가

---

## Issue 2-A — ApplyGuardrail API 파일명 숫자열 오탐

### 현상

ApplyGuardrail API(`source="INPUT"`)에 날짜 형식 숫자열이 포함된 파일명을 전달하면 CREDIT_DEBIT_CARD_NUMBER로 오탐.

### 재현

```
입력: "첨부된 파일 20260301_분기보고서.pdf를 분석해주세요."
출력: "첨부된 파일 {CREDIT_DEBIT_CARD_NUMBER}_분기보고서.pdf를 분석해주세요."
```

---

## Issue 2-B — Converse API Tool Call 파라미터 PII 마스킹

### 현상

Inline Guardrail이 적용된 Converse API에서 LLM이 생성한 `tool_use` 블록의 `input` 파라미터까지 마스킹됨.
Tool Call은 시스템 내부 통신이며 사용자에게 노출되지 않지만, 가드레일이 이를 최종 출력과 동일하게 처리.

### 재현 절차

1. Converse API에 `guardrailConfig` + `toolConfig` (FileSearch) 설정
2. PII로 감지될 수 있는 값이 포함된 파일명/검색어로 질문
3. LLM이 FileSearch Tool Call 생성
4. guardrail이 `tool_use` 블록의 파라미터를 마스킹
5. 마스킹된 파라미터가 Tool에 전달 → 파일 검색 실패

### 테스트 결과

| 입력 | Tool 파라미터 | PII 타입 | 결과 |
|------|-------------|----------|------|
| `홍길동_인사평가.pdf` | — | NAME | Tool 호출 자체 거부 |
| `고객_01098765432.csv` | `고객_{PHONE}.csv` | PHONE | 파일 검색 실패 |
| `직원_900101_급여명세.pdf` | 원본 유지 | — | 정상 |
| `20260301_분기보고서.pdf` | 원본 유지 | — | 정상 |
| `매출현황_20260415.xlsx` | 원본 유지 | — | 정상 |
| 검색어: `잠실점 2층 매장 매출 현황` | 원본 유지 | — | 정상 |
| 검색어: `서울시 강남구 역삼동 123-45` | — | ADDRESS | 입력 단계 마스킹, 모델이 재입력 요청 |

### PII 타입별 영향

- **NAME**: `{NAME}` 토큰이 출력에 포함 → 모델이 "파일명을 정확히 알려달라"며 Tool 호출 거부
- **ADDRESS**: 입력 단계에서 마스킹 → 모델이 "실제 주소를 입력해달라"고 재요청

### 실제 비즈니스 시나리오

```mermaid
sequenceDiagram
    participant U as 사용자
    participant G as Inline Guardrail
    participant L as LLM
    participant T as FileSearch Tool

    U->>G: "홍길동_인사평가.pdf에서 올해 평가 결과를 검색해줘"
    G->>L: "홍길동" → {NAME} 마스킹
    L->>U: "파일명에 {NAME} 부분이 채워지지 않은 것 같습니다.<br/>정확한 파일명을 알려주세요"
    Note over U: 정확한 파일명을<br/>이미 입력했으나 반복 요청됨
```
