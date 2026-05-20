"""
Seed ChromaDB with San Jose tenant law documents for semantic search.
Run once: python scripts/seed_legal_docs.py
"""
import asyncio
import sys
sys.path.insert(0, ".")

from tools.legal_search_tools import SJ_TENANT_PROTECTION_ORDINANCE, CA_TENANT_LAW_SUMMARY, SJ_RESOURCES
from db.vector_store import store_legal_doc


async def main():
    print("Seeding legal documents into ChromaDB...")

    sections = SJ_TENANT_PROTECTION_ORDINANCE.split("\n\n")
    for i, section in enumerate(sections):
        if section.strip():
            await store_legal_doc(
                doc_id=f"sjtpo_section_{i}",
                text=section.strip(),
                metadata={"source": "SJTPO", "section_index": i, "type": "ordinance"}
            )
    print(f"  ✓ Seeded {len(sections)} SJTPO sections")

    ca_sections = CA_TENANT_LAW_SUMMARY.split("\n\n")
    for i, section in enumerate(ca_sections):
        if section.strip():
            await store_legal_doc(
                doc_id=f"ca_law_section_{i}",
                text=section.strip(),
                metadata={"source": "CA_LAW", "section_index": i, "type": "statute"}
            )
    print(f"  ✓ Seeded {len(ca_sections)} CA law sections")

    for i, resource in enumerate(SJ_RESOURCES):
        text = f"{resource['name']}: {', '.join(resource.get('services', []))}. {resource.get('eligibility', '')}"
        await store_legal_doc(
            doc_id=f"sj_resource_{i}",
            text=text,
            metadata={"source": "SJ_RESOURCES", "name": resource["name"], "type": "resource"}
        )
    print(f"  ✓ Seeded {len(SJ_RESOURCES)} SJ resources")

    print("\nDone! Legal knowledge base is ready.")


if __name__ == "__main__":
    asyncio.run(main())
