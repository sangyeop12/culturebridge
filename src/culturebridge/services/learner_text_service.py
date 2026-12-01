"""Keep diagnostic copy out of learning surfaces, including legacy snapshots.

Apply only to service-authored prose, never to user input or official source panels.
Evidence quotations embedded in older prose can be protected explicitly.
"""

import re

INTERNAL_SENTENCES = (
    "추출의 역사적 의미는 추가 검토가 필요합니다.",
    "추출 후보의 의미 검토는 별도로 필요합니다.",
    "추출 값의 의미는 별도 검토가 필요합니다.",
    "의미·대상 범위는 추가 검토가 필요합니다.",
    "의미·범위는 검토가 필요합니다.",
    "의미 검토는 별도로 필요합니다.",
    "의미 대조는 추가 검토가 필요합니다.",
    "유형 적합성은 추가 검토가 필요합니다.",
    "범위 검토가 필요합니다.",
    "저장 당시의 자료를 바탕으로 한 학습용 검토 후보이며 역사적 의미 검증 완료가 아닙니다.",
    "문장별 인용·의미를 AI로 대조한 초안입니다.",
    "역사적 정확성의 최종 확인은 아니며 공식 원문과 검토가 필요합니다.",
    "AI 지지·반박 판정은 검토 후보이며 원문 인용 일치가 의미 검증 완료를 뜻하지 않습니다.",
    "AI 지지·반박 후보입니다.",
    "인용은 확인했지만 의미 검토가 필요합니다.",
    "원문 문장 일치를 확인했습니다.",
    "인용·출처 연결을 검사했습니다.",
    "항목 관련 원문 문장을 찾았습니다.",
    "양쪽 원문 표현의 후보입니다.",
    "모델 검색 계획·선정 후보입니다.",
    "관련 원문·추출 후보를 표시합니다.",
    "원문에 연결된 비교 후보입니다.",
)


def learner_text(text, *, quotes=()):
    """Remove known diagnostics without rewriting historical uncertainty or citations."""

    def clean(prose):
        prose = prose.replace(
            "AI가 만든 학습용 한국어 풀이 초안입니다. 공식 번역이 아니며 의미 검토가 필요합니다.",
            "학습용 한국어 풀이입니다. 공식 번역과 구분해 읽으세요.",
        )
        for sentence in INTERNAL_SENTENCES:
            prose = prose.replace(sentence, "")
        prose = prose.replace("저장된 추출 후보: ", "자료에 나온 설명: ")
        prose = re.sub(r"[ \t]{2,}", " ", prose)
        return prose

    spans = []
    for quote in quotes:
        if not quote:
            continue
        start = 0
        while (index := text.find(quote, start)) >= 0:
            spans.append((index, index + len(quote)))
            start = index + len(quote)
    # Older review_steps embedded quotations instead of structured evidence fields.
    spans.extend((m.start(1), m.end(1)) for m in re.finditer(r"원문: (.*?)(?= · |\n\n|$)", text))
    if not spans:
        return clean(text).strip(" ·\n\t")
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    pieces, cursor = [], 0
    for start, end in merged:
        pieces.append(clean(text[cursor:start]))
        pieces.append(text[start:end])
        cursor = end
    pieces.append(clean(text[cursor:]))
    return "".join(pieces).strip(" ·\n\t")
