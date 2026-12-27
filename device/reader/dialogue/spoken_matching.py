"""Conservative matching of final ASR text against reviewed question phrasings."""

import re
import unicodedata

_INTENTS = (("为什么", "为啥", "为何"), ("哪里", "哪儿", "什么地方"),
            ("什么时候", "何时", "几点"), ("怎么", "怎样", "如何"),
            ("多少", "几"), ("谁", "哪个人"), ("是否", "是不是", "会不会", "能不能"))
_NEGATION = re.compile(r"不|没|无|别|未|不能|不要|禁止")
_NUMBERS = re.compile(r"[0-9一二三四五六七八九十百千万两零〇]+")
_HAN = re.compile(r"[\u4e00-\u9fff]")
_ASR_QUESTION_FORMS = {
    "为什莫": "为什么",
    "为甚么": "为什么",
    "为什麽": "为什么",
    "为啥": "为什么",
    "为何": "为什么",
    "在哪儿": "在哪里",
    "在哪": "在哪里",
    "哪儿": "哪里",
    "什么地方": "哪里",
}
_LEADING_FILLERS = ("我想问一下", "我想知道", "你能告诉我", "请问", "我想问")
_QUESTION_FORM_PATTERN = re.compile("|".join(
    re.escape(form) + ("(?!里)" if form == "在哪" else "") for form in _ASR_QUESTION_FORMS))
_BOAT_TRANSCRIPT_PREFIXES = ("吃穿", "只穿", "直穿", "直川", "只船", "直传", "只传")
_BOAT_ACTIONS = ("落", "漂", "飘", "停", "回", "后来", "远航")


def normalize_spoken_question(text):
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text)
    text = text.strip().strip("？?。！! ")
    for prefix in _LEADING_FILLERS:
        if text.startswith(prefix) and len(text) - len(prefix) >= 4:
            text = text[len(prefix):].lstrip("，, ：:")
            break
    text = _QUESTION_FORM_PATTERN.sub(lambda match: _ASR_QUESTION_FORMS[match.group()], text)
    text = text.replace("后来这么样", "后来怎么样")
    return text.strip().strip("？?。！! ")


def _intent(text):
    return tuple(any(word in text for word in group) for group in _INTENTS)


def _distance(a, b, limit):
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    row = list(range(len(b) + 1))
    for i, left in enumerate(a, 1):
        next_row = [i]
        for j, right in enumerate(b, 1):
            next_row.append(min(next_row[-1] + 1, row[j] + 1, row[j - 1] + (left != right)))
        if min(next_row) > limit:
            return limit + 1
        row = next_row
    return row[-1]


def select_spoken_alias(query, reviewed):
    """Return a reviewed alias only when the best answer is unambiguous.

    `reviewed` contains (answer, alias) pairs already scoped to the active reading.
    This handles small transcription errors without inventing an answer.
    """
    query = normalize_spoken_question(query)
    if not 5 <= len(query) <= 40 or not _HAN.search(query):
        return None
    candidates = []
    for answer, alias in reviewed:
        key = normalize_spoken_question(alias)
        candidate_query = query
        # Only repair an observed boat-name ASR prefix against an existing
        # reviewed boat question with a matching action. Keep other nouns intact.
        if key.startswith("纸船"):
            for prefix in _BOAT_TRANSCRIPT_PREFIXES:
                if query.startswith(prefix) and query[len(prefix):].startswith(_BOAT_ACTIONS):
                    candidate_query = "纸船" + query[len(prefix):]
                    break
        if (not 5 <= len(key) <= 40 or abs(len(candidate_query) - len(key)) > 2
                or _intent(candidate_query) != _intent(key)
                or _NEGATION.findall(candidate_query) != _NEGATION.findall(key)
                or _NUMBERS.findall(candidate_query) != _NUMBERS.findall(key)):
            continue
        limit = 2 if min(len(query), len(key)) >= 8 else 1
        distance = _distance(candidate_query, key, limit)
        if distance <= limit:
            candidates.append((distance, answer, alias))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    best_distance, best_answer, alias = candidates[0]
    # A nearby competing answer is unsafe even when it is one edit farther away.
    if any(answer != best_answer and distance <= best_distance + 1
           for distance, answer, _ in candidates[1:]):
        return None
    return alias
