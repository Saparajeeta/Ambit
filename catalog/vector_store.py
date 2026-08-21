import os
import json
import chromadb
from chromadb.utils import embedding_functions

CATALOG_PATH = os.path.join(os.path.dirname(__file__), 'catalog.json')
DB_PATH = os.path.join(os.path.dirname(__file__), '..', 'chroma_db')

def get_chroma_client():
    return chromadb.PersistentClient(path=DB_PATH)

def ingest_catalog():
    print("Ingesting catalog into ChromaDB...")
    with open(CATALOG_PATH, 'r') as f:
        catalog = json.load(f)

    client = get_chroma_client()
    
    # Use the default sentence-transformers model
    sentence_transformer_ef = embedding_functions.SentenceTransformerEmbeddingFunction(model_name="all-MiniLM-L6-v2")
    
    # Create or get collection
    collection = client.get_or_create_collection(
        name="razorpay_products",
        embedding_function=sentence_transformer_ef
    )
    
    ids = []
    documents = []
    metadatas = []
    
    for item in catalog:
        ids.append(item["id"])
        # The document is what gets embedded. We combine name and description for rich semantic search.
        documents.append(f"{item['name']}: {item['description']}")
        metadatas.append({
            "name": item["name"],
            "price_inr": item["price_inr"],
            "category": item["category"],
            "merchant_id": item["merchant_id"]
        })
        
    # Upsert data into ChromaDB
    collection.upsert(
        ids=ids,
        documents=documents,
        metadatas=metadatas
    )
    print(f"Successfully ingested {len(catalog)} items into ChromaDB.")

def query_catalog(query_text: str, merchant_id: str, n_results: int = 3) -> list:
    """
    Searches the vector database for the top `n_results` items matching the query.
    Returns a list of dicts formatted like the original catalog items.
    """
    client = get_chroma_client()
    sentence_transformer_ef = embedding_functions.SentenceTransformerEmbeddingFunction(model_name="all-MiniLM-L6-v2")
    
    try:
        collection = client.get_collection(
            name="razorpay_products",
            embedding_function=sentence_transformer_ef
        )
    except ValueError:
        # Collection doesn't exist yet, return empty or fallback
        print("Warning: ChromaDB collection not found. Did you run ingest_catalog()?")
        return []

    results = collection.query(
        query_texts=[query_text],
        n_results=n_results,
        where={"merchant_id": merchant_id}
    )
    
    # Format results to match catalog.json structure
    matched_items = []
    if results['ids'] and len(results['ids']) > 0:
        for i in range(len(results['ids'][0])):
            item_id = results['ids'][0][i]
            meta = results['metadatas'][0][i]
            doc = results['documents'][0][i]
            # Reconstruct item
            matched_items.append({
                "id": item_id,
                "name": meta["name"],
                "price_inr": meta["price_inr"],
                "category": meta["category"],
                "description": doc.split(": ", 1)[1] if ": " in doc else doc
            })
            
    return matched_items

if __name__ == "__main__":
    ingest_catalog()
