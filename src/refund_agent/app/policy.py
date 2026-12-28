import re

from refund_agent.app.rules import RULES_FILE

POLICY_FILE = RULES_FILE.with_name("refund-policy.md")


def policy_sections() -> list[dict[str, str]]:
    """The numbered sections of the written policy."""
    found = re.findall(r"^\*\*(\d+\.\d+) (.+?)\.\*\* (.+?)(?=\n\n|\Z)", POLICY_FILE.read_text(), re.M | re.S)
    return [{"id": id, "title": title, "text": " ".join(text.split())} for id, title, text in found]
