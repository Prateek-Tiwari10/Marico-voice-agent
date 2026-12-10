"""The order being built during a call: validation, read-back and confirmation.

States: draft -> read_back -> confirmed, or cancelled. Any change after a read-back sends
the order back to draft, so a fresh full read-back is needed before it can be confirmed.
Every method returns a result dict; problems come back as data for the agent to say.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from app.data import CallContext, DataStore, format_inr

DRAFT, READ_BACK, CONFIRMED, CANCELLED = "draft", "read_back", "confirmed", "cancelled"


@dataclass
class OrderLine:
    sku_id: str
    product: str
    pack_size: str
    qty: int
    unit_price: int

    @property
    def line_value(self) -> int:
        return self.qty * self.unit_price

    def as_dict(self) -> dict:
        return {
            "sku_id": self.sku_id,
            "product": self.product,
            "pack_size": self.pack_size,
            "qty": self.qty,
            "unit_price": self.unit_price,
            "line_value": self.line_value,
        }


def _error(code: str, message: str, **extra) -> dict:
    return {"ok": False, "error": code, "message": message, **extra}


class Order:
    """A cart for one retailer, checked against the call's stock snapshot."""

    def __init__(self, ctx: CallContext, call_id: str, language: str = ""):
        self.ctx = ctx
        self.call_id = call_id
        self.language = language
        self.lines: dict[str, OrderLine] = {}
        self.state = DRAFT
        self.order_id: str | None = None
        self.created_at: str | None = None
        self.read_back_count = 0

    @property
    def total(self) -> int:
        return sum(line.line_value for line in self.lines.values())

    def _changed(self) -> None:
        if self.state == READ_BACK:
            self.state = DRAFT

    def _check(self, sku_id: str, qty) -> dict | None:
        if self.state in (CONFIRMED, CANCELLED):
            return _error("order_closed", f"The order is already {self.state}")
        product = self.ctx.products.get(sku_id)
        if product is None:
            return _error("unknown_sku", f"{sku_id} is not in the catalogue")
        if not isinstance(qty, int) or isinstance(qty, bool):
            return _error("invalid_qty", "Quantity must be a whole number of packs")
        if qty < max(product.moq, 1):
            return _error("below_moq", f"Minimum order for {product.label} is {max(product.moq, 1)}")
        stock = self.ctx.stock.get(sku_id, 0)
        if stock <= 0:
            return _error("out_of_stock", f"{product.label} is out of stock at the distributor", available=0)
        if qty > stock:
            return _error("exceeds_stock", f"Only {stock} of {product.label} available", available=stock)
        return None

    def add(self, sku_id: str, qty: int, mode: str | None = None) -> dict:
        """Adds a line. If the SKU is already in the cart, mode must say 'add' or 'replace'."""
        sku_id = sku_id.strip().upper()
        existing = self.lines.get(sku_id)
        if existing and mode not in ("add", "replace"):
            return _error(
                "already_in_cart",
                f"{existing.product} {existing.pack_size} is already in the order with {existing.qty}; "
                "ask whether to add to it or replace it",
                current_qty=existing.qty,
            )
        total_qty = existing.qty + qty if existing and mode == "add" and isinstance(qty, int) else qty
        problem = self._check(sku_id, total_qty)
        if problem:
            return problem
        product = self.ctx.products[sku_id]
        self.lines[sku_id] = OrderLine(sku_id, product.name, product.pack_size, total_qty, product.price)
        self._changed()
        return {"ok": True, "line": self.lines[sku_id].as_dict(), "order_total": self.total, "state": self.state}

    def update(self, sku_id: str, qty: int) -> dict:
        sku_id = sku_id.strip().upper()
        if sku_id not in self.lines:
            return _error("not_in_cart", f"{sku_id} is not in the order")
        return self.add(sku_id, qty, mode="replace")

    def remove(self, sku_id: str) -> dict:
        sku_id = sku_id.strip().upper()
        if self.state in (CONFIRMED, CANCELLED):
            return _error("order_closed", f"The order is already {self.state}")
        if sku_id not in self.lines:
            return _error("not_in_cart", f"{sku_id} is not in the order")
        del self.lines[sku_id]
        self._changed()
        return {"ok": True, "removed": sku_id, "order_total": self.total, "state": self.state}

    def summary(self) -> dict:
        return {
            "state": self.state,
            "lines": [line.as_dict() for line in self.lines.values()],
            "order_value": self.total,
            "order_value_text": format_inr(self.total),
        }

    def read_back(self) -> dict:
        """Moves the order to read_back; the agent must now read every line and the total."""
        if self.state in (CONFIRMED, CANCELLED):
            return _error("order_closed", f"The order is already {self.state}")
        if not self.lines:
            return _error("empty_order", "There is nothing in the order yet")
        self.state = READ_BACK
        self.read_back_count += 1
        return {"ok": True, **self.summary()}

    def confirm(self, store: DataStore) -> dict:
        """Confirms after a read-back with no change since. Re-checks live stock and reserves
        it line by line; if any line fails, earlier reservations are released."""
        if self.state == CONFIRMED:
            return {"ok": True, "order_id": self.order_id, **self.summary()}
        if self.state != READ_BACK:
            return _error("read_back_needed", "Read back the full order and get a clear yes before confirming")

        reserved = []
        for line in self.lines.values():
            if not store.reserve_stock(self.ctx.distributor_id, line.sku_id, line.qty):
                for done in reserved:
                    store.release_stock(self.ctx.distributor_id, done.sku_id, done.qty)
                available = store.get_stock(self.ctx.distributor_id, line.sku_id)
                self.ctx.stock[line.sku_id] = available
                self.state = DRAFT
                return _error(
                    "stock_changed",
                    f"Stock of {line.product} {line.pack_size} has dropped to {available}; revise and read back again",
                    sku_id=line.sku_id,
                    available=available,
                )
            reserved.append(line)

        for line in self.lines.values():
            self.ctx.stock[line.sku_id] = store.get_stock(self.ctx.distributor_id, line.sku_id)
        self.state = CONFIRMED
        self.created_at = datetime.now().isoformat(timespec="seconds")
        self.order_id = f"ORD-{datetime.now():%Y%m%d}-{self.ctx.retailer.retailer_id}-{uuid.uuid4().hex[:6].upper()}"
        return {"ok": True, "order_id": self.order_id, **self.summary()}

    def cancel(self) -> dict:
        if self.state == CONFIRMED:
            return _error("order_closed", "A confirmed order cannot be cancelled on the call")
        self.state = CANCELLED
        return {"ok": True, "state": self.state}

    def record(self) -> dict:
        """The order record written to outputs/orders/."""
        retailer = self.ctx.retailer
        return {
            "order_id": self.order_id,
            "retailer_id": retailer.retailer_id,
            "retailer_name": retailer.name,
            "distributor_id": self.ctx.distributor_id,
            "lines": [line.as_dict() for line in self.lines.values()],
            "order_value": self.total,
            "currency": "INR",
            "status": self.state,
            "language": self.language,
            "call_id": self.call_id,
            "created_at": self.created_at,
        }
