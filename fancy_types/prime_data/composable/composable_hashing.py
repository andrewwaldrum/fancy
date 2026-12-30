#!/usr/bin/env python3

import hashlib
from typing import Dict, List, Optional
from dataclasses import dataclass

# --- Fast Hash Function ---
def fast_hash(content: str) -> int:
    """Compute a fast 64-bit hash using blake2b."""
    return int.from_bytes(hashlib.blake2b(content.encode(), digest_size=8).digest(), "big") or 1

# --- Document Data Class ---
@dataclass
class Document:
    id: str
    content: str
    hash: int
    parents: List[str]

# --- Document Store ---
class FastDocStore:
    def __init__(self):
        self.docs: Dict[str, Document] = {}
        self.doc_relations: Dict[str, List[str]] = {}  # doc -> children
    
    def add_document(self, doc_id: str, content: str, parents: Optional[List[str]] = None):
        """Add a document with optional parent relationships."""
        h = fast_hash(content)
        doc = Document(id=doc_id, content=content, hash=h, parents=parents or [])
        self.docs[doc_id] = doc
        for p in doc.parents:
            self.doc_relations.setdefault(p, []).append(doc_id)
    
    def get_document_hash(self, doc_id: str) -> int:
        """Get the hash of a document (just its own content)."""
        return self.docs[doc_id].hash
    
    def get_composed_hash(self, doc_id: str) -> int:
        """
        Compute a hash representing a document and all of its parents recursively.
        Uses multiplicative composition of hashes.
        """
        doc = self.docs[doc_id]
        composed_hash = doc.hash
        for p in doc.parents:
            composed_hash = (composed_hash * self.get_composed_hash(p)) & ((1 << 64) - 1)
        return composed_hash
    
    def merge_documents(self, doc_ids: List[str]) -> int:
        """Combine the hashes of multiple documents to create a merged hash."""
        merged_hash = 1
        for d in doc_ids:
            merged_hash = (merged_hash * self.get_composed_hash(d)) & ((1 << 64) - 1)
        return merged_hash

# --- Demo ---
store = FastDocStore()

# Add some documents
store.add_document("A", "Hello World")        # base document
print(f"Document A added: {store.docs['A']}")
store.add_document("B", "Second Document")    # another base document
print(f"Document B added: {store.docs['B']}")
store.add_document("C", "Child of A", parents=["A"])  # document with parent A
print(f"Document C added: {store.docs['C']}")
store.add_document("D", "Child of A and B", parents=["A", "B"])
print(f"Document D added: {store.docs['D']}")
# Document D has parents A and B, so it will include their hashes in its composed hash.
# Get hashes
hash_A = store.get_document_hash("A")
hash_D = store.get_document_hash("D")

# Composed hash for D (includes A and B)
composed_D = store.get_composed_hash("D")

# Merge multiple docs
merged_AB = store.merge_documents(["A", "B"])

# Print results
print("Document A hash:", hash_A)
print("Document D hash:", hash_D)
print("Composed hash of D (includes parents):", composed_D)
print("Merged hash of A and B:", merged_AB)