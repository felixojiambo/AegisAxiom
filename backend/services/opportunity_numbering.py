"""Race-safe per-year counter for opportunity tracking numbers.

Format: OPP-YYYY-NNNNNN
  - "OPP-" literal prefix
  - YYYY  = 4-digit UTC year of creation
  - NNNNNN = zero-padded sequential counter, resets each year

Phase 3a (D4): the counter lives in the Postgres ``opportunity_counters`` table,
one row per year (``year`` PK, ``seq``). Allocation is ONE statement,
``INSERT … ON CONFLICT (year) DO UPDATE SET seq = seq + 1 RETURNING seq``
(``OpportunitiesRepository.allocate_tracking_number``). The row lock serialises
concurrent allocators, so numbers never collide, and a new year starts at 1.
The allocation runs in the caller's transaction, so a failed opportunity insert
rolls its number back. That is a gap-free improvement over the Mongo ``$inc``,
which burned the number.

The returned tracking_number is formatted for display and carries no other
meaning (the director uses it to key Telarus deal-reg verifications).
"""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from repositories.opportunities import OpportunitiesRepository


async def generate_opportunity_tracking_number(pg: AsyncSession, *, now: Optional[datetime] = None) -> str:
    """Allocate the next tracking number for the current (or given) UTC year."""
    year = (now or datetime.now(timezone.utc)).year
    return await OpportunitiesRepository(pg).allocate_tracking_number(year=year)
