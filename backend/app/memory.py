"""Optional local Chroma memory, with SQLite chat history as the source of truth."""
import hashlib
import logging
import math
import os
import re
from pathlib import Path

from .store import Store

DIMENSIONS = 256


def embed(text: str) -> list[float]:
    """A deterministic local embedding; avoids another hosted model/key for memory."""
    vector = [0.0] * DIMENSIONS
    for word in re.findall(r"[a-zA-Z0-9_./-]{2,}", text.lower()):
        digest = hashlib.blake2b(word.encode(), digest_size=4).digest()
        bucket = int.from_bytes(digest, "big") % DIMENSIONS
        vector[bucket] += 1 if digest[0] & 1 else -1
    length = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / length for value in vector]


class WorkspaceMemory:
    def __init__(self, store: Store, directory: Path):
        self.store = store
        self.collection = None
        self.reason = "Chroma is not installed"
        try:
            os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
            import chromadb
            from chromadb.config import Settings
            logging.getLogger("chromadb.telemetry.product.posthog").setLevel(logging.CRITICAL)
            directory.mkdir(parents=True, exist_ok=True)
            client = chromadb.PersistentClient(
                path=str(directory),
                settings=Settings(anonymized_telemetry=False),
            )
            self.collection = client.get_or_create_collection("workspace_memory")
            self.reason = "ready"
        except Exception as exc:  # history continues to work even if vector memory is unavailable
            self.reason = f"unavailable: {type(exc).__name__}"

    @property
    def enabled(self) -> bool:
        return self.collection is not None

    def remember(self, project_id: int, role: str, content: str, kind: str = "chat") -> None:
        self.store.add_message(project_id, role, content, kind)
        if not self.collection or not content.strip():
            return
        message = self.store.messages(project_id, 1)[0]
        self.collection.upsert(ids=[f"{project_id}:{message['id']}"], documents=[content],
                               embeddings=[embed(content)], metadatas=[{"project_id": project_id, "role": role, "kind": kind}])

    def recall(self, project_id: int, query: str, limit: int = 4) -> str:
        if not self.collection or not query.strip():
            return ""
        try:
            result = self.collection.query(query_embeddings=[embed(query)], n_results=limit,
                                           where={"project_id": project_id}, include=["documents"])
            return "\n".join(result.get("documents", [[]])[0])[:6000]
        except Exception:
            return ""

    def forget(self, project_id: int) -> None:
        if not self.collection:
            return
        try:
            self.collection.delete(where={"project_id": project_id})
        except Exception:
            pass
