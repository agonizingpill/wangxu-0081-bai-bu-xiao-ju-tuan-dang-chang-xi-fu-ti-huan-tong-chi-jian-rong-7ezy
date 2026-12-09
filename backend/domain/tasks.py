"""Score spare wardrobes on the worker."""
from core.errors import DomainError
from domain.candidate_rack import rank, rank_open_cases


def run(conn, kind, payload):
    if kind == "rank_cast_alternative":
        return rank(conn, payload["code"])
    if kind == "rank_cast_batch":
        return rank_open_cases(conn)
    raise DomainError(422, "Unknown wardrobe match task")
