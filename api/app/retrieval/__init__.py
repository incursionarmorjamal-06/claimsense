from api.app.retrieval.bm25 import search_clauses_local


def search_clauses(query: str, product: str | None = None, k: int = 5, data_dir: str | None = None):
    return search_clauses_local(query, product=product, k=k, data_dir=data_dir)
