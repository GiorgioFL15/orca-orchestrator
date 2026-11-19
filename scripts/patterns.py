"""Secret patterns and the placeholder rule, shared by verify and the leak scan. Stdlib only."""
import re

_VALUE = r"""["']?(?P<v>[^\s"',;]{8,})"""
SECRET_PATTERNS = [
    ("private_key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("notion_token", re.compile(r"\b(?:secret_|ntn_)[A-Za-z0-9]{30,}")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}")),
    ("generic_secret", re.compile(
        r"(?i)(?<![\w.-])[\w.-]{0,128}(?:secret|token|passw(?:or)?d|api[_-]?key|private[_-]?key)"
        r"[\w.-]{0,128}\s*[:=]\s*" + _VALUE)),
]
# one line per pattern for the QA message: the rule that fired and the usual fix
RULES = {
    "private_key": "a private key block. Remove it; never commit key material",
    "aws_key": "an AWS access key id. Remove it and read credentials from the environment",
    "github_token": "a GitHub token. Remove it and read it from the environment",
    "slack_token": "a Slack token. Remove it and read it from the environment",
    "notion_token": "a Notion token. Remove it and read it from the environment",
    "anthropic_key": "an Anthropic API key. Remove it and read it from the environment",
    "openai_key": "an OpenAI-style API key. Remove it and read it from the environment",
    "generic_secret": "a literal value assigned to a name containing secret, token, password, api key or "
                      "private key. Read it from the environment, or in tests and examples use an obvious "
                      "placeholder such as <value> or changeme",
}
_PLACEHOLDER_WORDS =("example", "changeme", "xxxx", "your-", "your_", "placeholder", "dummy", "${", "{{")


def is_placeholder(value: str) -> bool:
    v = value.strip().strip("\"'").lower()
    if not v or len(set(v)) == 1 or any(w in v for w in _PLACEHOLDER_WORDS):
        return True
    return v.startswith("<") and v.endswith(">")


def find_secrets(line: str) -> list[str]:
    """Names of the patterns that match this line (placeholder generic values skipped)."""
    out = []
    for name, rx in SECRET_PATTERNS:
        for m in rx.finditer(line):
            if name == "generic_secret" and is_placeholder(m.group("v")):
                continue
            out.append(name)
            break
    return out


def redact(text: str) -> str:
    for name, rx in SECRET_PATTERNS:
        if name == "generic_secret":
            text = rx.sub(lambda m: m.group(0)[:m.start("v") - m.start()] + "[REDACTED]"
                          if not is_placeholder(m.group("v")) else m.group(0), text)
        else:
            text = rx.sub("[REDACTED]", text)
    return text
