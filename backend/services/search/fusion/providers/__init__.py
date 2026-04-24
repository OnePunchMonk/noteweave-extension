"""
services/search/fusion/providers — One module per paper source.

Every provider exposes:
    async def search(ctx: SearchContext) -> list[UniformPaper]

SearchContext carries query/keywords/sort/page/filters. The provider is
responsible for its own rate limits and timeouts; fusion wraps each call
with a timeout via utils.run_with_timeout.
"""
from services.search.fusion.providers.base import SearchContext

__all__ = ["SearchContext"]
