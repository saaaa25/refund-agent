import os
import re

import numpy as np

from refund_agent.app.rules import RULES_FILE

POLICY_FILE = RULES_FILE.with_name("refund-policy.md")


def policy_sections() -> list[dict[str, str]]:
    """The numbered sections of the written policy."""
    found = re.findall(r"^\*\*(\d+\.\d+) (.+?)\.\*\* (.+?)(?=\n\n|\Z)", POLICY_FILE.read_text(), re.M | re.S)
    return [{"id": id, "title": title, "text": " ".join(text.split())} for id, title, text in found]


class PolicySearch:
    """Finds the policy sections closest in meaning to a text.

    The policy has a dozen sections, so their vectors stay in memory. The embedding model is a file
    in the image: nothing is downloaded and no text leaves the machine.
    """

    def __init__(self, limit: int = 5):
        from fastembed import TextEmbedding  # Heavy, and the API only needs the texts above.

        self.limit = limit
        self.sections = policy_sections()
        self.model = TextEmbedding(
            "BAAI/bge-small-en-v1.5", specific_model_path=os.environ["EMBEDDING_MODEL_PATH"], threads=1
        )
        texts = [f"{section['title']}. {section['text']}" for section in self.sections]
        self.vectors = np.array(list(self.model.passage_embed(texts)))

    def __call__(self, text: str) -> list[dict[str, str]]:
        [query] = self.model.query_embed(text)
        # The vectors have length 1, so the dot product is the cosine similarity.
        closest = np.argsort(-(self.vectors @ query))[: self.limit]
        return [self.sections[i] for i in sorted(closest)]
