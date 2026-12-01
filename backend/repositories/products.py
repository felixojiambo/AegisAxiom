"""Products repository (Phase 3a): the one data-access path for ``products``.

Returns ``routes/products.py:Product`` (the stored model, extended, D24).
``created_at`` / ``updated_at`` are TEXT (the model types them ``str``). A writer
holding a datetime has it stored as ``isoformat()``, the string FastAPI rendered
for the Mongo-stored datetime.

Ported: ``seed_sow_products`` anchored ``$regex ^(MAT-|HW-|PROD-)`` on sku ->
``delete_products_with_sku_prefixes`` (``LIKE 'MAT-%' OR …``; no trigram needed).
``distributor_id`` sets to NULL when its distributor is deleted (FK, D26).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional, Sequence

from sqlalchemy import delete, func, or_, select

from db.models.catalog import ProductRow
from repositories._rows import apply_patch, fields_for, to_model
from repositories.base import BaseRepository


def _product_model():
    # routes/products.py imports the router stack; import lazily to keep the
    # repository importable from services that never load routes.
    from routes.products import Product
    return Product


def _iso(doc: dict) -> dict:
    out = dict(doc)
    for k in ("created_at", "updated_at"):
        if isinstance(out.get(k), datetime):
            out[k] = out[k].isoformat()
    for k in ("retail_pricing", "msp_pricing", "contractor_pricing"):
        v = out.get(k)
        if hasattr(v, "model_dump"):
            out[k] = v.model_dump()
    return out


class ProductsRepository(BaseRepository):

    def _m(self, row):
        return to_model(_product_model(), row)

    async def get_product(self, product_id: str):
        return self._m(await self.session.get(ProductRow, product_id))

    async def get_products_by_ids(self, product_ids: Sequence[str]) -> list:
        if not product_ids:
            return []
        rows = (await self.session.execute(select(ProductRow).where(
            ProductRow.product_id.in_(list(product_ids))))).scalars().all()
        return [self._m(r) for r in rows]

    async def get_active_by_sku(self, sku: str, *, exclude_product_id: Optional[str] = None):
        where = [ProductRow.sku == sku, ProductRow.is_active.is_(True)]
        if exclude_product_id:
            where.append(ProductRow.product_id != exclude_product_id)
        row = (await self.session.execute(select(ProductRow).where(*where).limit(1))).scalar_one_or_none()
        return self._m(row)

    async def list_products(self) -> list:
        rows = (await self.session.execute(select(ProductRow))).scalars().all()
        return [self._m(r) for r in rows]

    async def list_active_products(self, *, item_category: Optional[str] = None, limit: int = 500) -> list:
        """``GET /admin/products``: active products, optional category, cap 500 (unsorted, as before)."""
        where = [ProductRow.is_active.is_(True)]
        if item_category:
            where.append(ProductRow.item_category == item_category)
        rows = (await self.session.execute(select(ProductRow).where(*where).limit(limit))).scalars().all()
        return [self._m(r) for r in rows]

    async def count_active_for_distributor(self, distributor_id: str) -> int:
        return (await self.session.execute(select(func.count()).select_from(ProductRow).where(
            ProductRow.distributor_id == distributor_id, ProductRow.is_active.is_(True)))).scalar_one()

    async def create_product(self, doc: dict):
        row = ProductRow(**fields_for(ProductRow, _iso(doc)))
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return self._m(row)

    async def update_product(self, product_id: str, updates: dict):
        row = await self.session.get(ProductRow, product_id)
        if row is None:
            return None
        apply_patch(row, _iso(updates), immutable=("product_id",))
        await self.session.flush()
        return self._m(row)

    async def delete_products_with_sku_prefixes(self, prefixes: Sequence[str]) -> int:
        conds = [ProductRow.sku.like(p.replace("%", "\\%").replace("_", "\\_") + "%", escape="\\")
                 for p in prefixes]
        res = await self.session.execute(delete(ProductRow).where(or_(*conds)))
        return res.rowcount
