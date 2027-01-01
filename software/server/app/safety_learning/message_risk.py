"""Local advisory classification. Never stores or forwards message content."""

from dataclasses import dataclass
import re
import unicodedata


@dataclass(frozen=True)
class RiskHint:
    categories: tuple[str, ...]

    @property
    def show_hint(self):
        return bool(self.categories)


_RULES = (
    ("money_request", re.compile(r"(?:给我|借我|向你要|发给我).{0,5}(?:钱|红包|零花钱)|(?:找你要|索要).{0,3}(?:红包|零花钱)|把.{0,4}(?:钱|红包).{0,3}(?:转给我|发给我|给我)")),
    ("transfer_pressure", re.compile(r"(?:赶紧|马上|立刻|快点|现在就|尽快).{0,8}(?:转账|打钱|汇款|付款|转钱)|快把钱转过来|(?:转账|打钱|汇款|付款|转钱).{0,5}(?:别告诉|不要告诉|保密)")),
    ("credential_request", re.compile(r"(?:发给我|告诉我|提供|发来|给我).{0,5}(?:验证码|支付密码|银行卡密码)|把(?:验证码|支付密码|银行卡密码)(?:发给我|告诉我|给我)")),
)
_NEGATED = re.compile(r"(?:不要|别|不用|不必|不能|不应|切勿|拒绝|不需要|不)$")


def _matches(pattern, text):
    return any(not _NEGATED.search(text[max(0, match.start() - 5):match.start()])
               for match in pattern.finditer(text))


def classify_message(text: str) -> RiskHint:
    """Return advisory categories only. The caller must obtain platform consent separately."""
    if not isinstance(text, str) or not 1 <= len(text) <= 500:
        raise ValueError("invalid message")
    normalized = unicodedata.normalize("NFKC", text)
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in normalized):
        raise ValueError("invalid message")
    compact = "".join(normalized.split())
    if not compact:
        raise ValueError("invalid message")
    return RiskHint(tuple(name for name, pattern in _RULES if _matches(pattern, compact)))
