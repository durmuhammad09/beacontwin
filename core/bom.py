"""
Bills of materials (manufacturers), tenant-scoped.

A BOM line says: one base unit of the PARENT needs `quantity_per` base
units of the COMPONENT (in the component's own base unit). Scrap is added on
top:

    gross quantity = quantity_per / (1 - scrap_rate)       0 <= scrap_rate < 1

A line is valid from valid_from to valid_to, both inclusive; an empty end is
open. Lines for the same parent and component may not overlap in time, so a
recipe change is recorded as a new line (like supplier offer prices).

Rules (enforced here, for single writes and imports alike):
    - only FINISHED and COMPONENT products have a BOM (can be a parent)
    - no cycles: a product can never need itself, directly or through
      sub-assemblies. Checked against EVERY line of the company, whatever its
      validity window: a structure that is cyclic for any combination of
      dates makes no sense, and this keeps the check simple and strict.
    - at most MAX_DEPTH levels below a top-level product
    - every write takes a company-wide lock first (a PostgreSQL transaction
      advisory lock), so two concurrent writes (A -> B and B -> A) cannot each
      pass the cycle check and together create a cycle. SQLite serialises
      writers anyway.

Planning (core.services) uses the lines valid TODAY. Dependent demand is
exploded at network level: a component's demand is its own (independent)
demand plus, for every parent, the parent's total daily demand x the gross
quantity, through every level (parents are planned before their components).
"""

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import and_, func, or_, text
from sqlalchemy.orm import Session

from core.errors import ConflictError, NotFoundError
from core.money import ONE, ZERO, dec, q4, q_factor
from database.models import BomLine, InventoryLevel, Product


PRODUCT_TYPES = ("RAW", "COMPONENT", "FINISHED", "RESALE")
MAKE_TYPES = ("FINISHED", "COMPONENT")  # may have a bill of materials

MAX_DEPTH = 20  # component levels below a top-level product
BATCH = 5000

# pg_advisory_xact_lock(namespace, company_id): "BOM" in ASCII.
LOCK_NAMESPACE = 0x424F4D


def gross_quantity(quantity_per, scrap_rate) -> Decimal:
    """Component quantity per parent unit including scrap (exact, unrounded)."""

    return dec(quantity_per) / (ONE - (dec(scrap_rate) or ZERO))


# ============================================================
# GRAPH
# ============================================================

@dataclass(frozen=True)
class Edge:
    line_id: int
    parent_id: int
    component_id: int
    quantity_per: Decimal
    scrap_rate: Decimal
    gross: Decimal
    valid_from: Optional[date]
    valid_to: Optional[date]

    @property
    def gross_f(self) -> float:
        return float(self.gross)


class Graph:
    """The company's BOM lines as an in-memory graph (parent -> components)."""

    def __init__(self, edges: Iterable[Edge] = ()):
        self.children: Dict[int, List[Edge]] = defaultdict(list)
        self.parents: Dict[int, List[Edge]] = defaultdict(list)

        for edge in edges:
            self.add(edge)

    def add(self, edge: Edge) -> None:
        self.children[edge.parent_id].append(edge)
        self.parents[edge.component_id].append(edge)

    @property
    def empty(self) -> bool:
        return not self.children

    @property
    def nodes(self) -> set:
        return {n for n, edges in self.children.items() if edges} | {n for n, edges in self.parents.items() if edges}

    def has_parents(self, product_id: int) -> bool:
        return bool(self.parents.get(product_id))

    def has_children(self, product_id: int) -> bool:
        return bool(self.children.get(product_id))

    def _walk(self, start: int, step) -> set:
        seen, queue = set(), deque([start])

        while queue:
            for nxt in step(queue.popleft()):
                if nxt not in seen and nxt != start:
                    seen.add(nxt)
                    queue.append(nxt)

        return seen

    def ancestors(self, product_id: int) -> set:
        return self._walk(product_id, lambda n: [e.parent_id for e in self.parents.get(n, ())])

    def descendants(self, product_id: int) -> set:
        return self._walk(product_id, lambda n: [e.component_id for e in self.children.get(n, ())])

    def path(self, start: int, goal: int) -> Optional[List[int]]:
        """A component path start -> ... -> goal (following parent -> component), or None."""

        previous, queue = {start: None}, deque([start])

        while queue:
            node = queue.popleft()

            if node == goal:
                chain = []

                while node is not None:
                    chain.append(node)
                    node = previous[node]

                return chain[::-1]

            for edge in self.children.get(node, ()):
                if edge.component_id not in previous:
                    previous[edge.component_id] = node
                    queue.append(edge.component_id)

        return None

    def height_above(self, product_id: int) -> int:
        """Longest chain of parents above a product (0: top level)."""

        return self._longest(product_id, lambda n: [e.parent_id for e in self.parents.get(n, ())])

    def height_below(self, product_id: int) -> int:
        """Longest chain of components below a product (0: no BOM)."""

        return self._longest(product_id, lambda n: [e.component_id for e in self.children.get(n, ())])

    def _longest(self, start: int, step) -> int:
        memo, on_stack = {}, set()

        def longest(node: int) -> int:
            if node in memo:
                return memo[node]

            if node in on_stack or len(on_stack) > MAX_DEPTH * 4:
                return 0  # corrupt data (a cycle written with raw SQL): stop

            on_stack.add(node)
            memo[node] = max((1 + longest(n) for n in step(node)), default=0)
            on_stack.discard(node)
            return memo[node]

        return longest(start)

    def topological(self, nodes: Optional[Iterable[int]] = None) -> List[int]:
        """
        Nodes with every parent before its components (Kahn). Nodes on a
        cycle, which only raw SQL could write, are left out rather than
        breaking planning for the whole company.
        """

        nodes = set(nodes) if nodes is not None else self.nodes
        indegree = {n: 0 for n in nodes}

        for n in nodes:
            for edge in self.children.get(n, ()):
                if edge.component_id in indegree:
                    indegree[edge.component_id] += 1

        queue = deque(sorted(n for n, d in indegree.items() if d == 0))
        order = []

        while queue:
            node = queue.popleft()
            order.append(node)

            for edge in self.children.get(node, ()):
                if edge.component_id in indegree:
                    indegree[edge.component_id] -= 1

                    if indegree[edge.component_id] == 0:
                        queue.append(edge.component_id)

        return order


def active_filter(on: Optional[date] = None):
    """SQL condition: the line is valid on `on` (default today)."""

    on = on or date.today()
    return and_(
        or_(BomLine.valid_from.is_(None), BomLine.valid_from <= on),
        or_(BomLine.valid_to.is_(None), BomLine.valid_to >= on),
    )


def is_active(line, on: Optional[date] = None) -> bool:
    on = on or date.today()
    return (line.valid_from is None or line.valid_from <= on) and (line.valid_to is None or line.valid_to >= on)


def _edge(row) -> Edge:
    quantity, scrap = dec(row.quantity_per), dec(row.scrap_rate) or ZERO
    return Edge(
        row.id, row.parent_product_id, row.component_product_id, quantity, scrap,
        gross_quantity(quantity, scrap), row.valid_from, row.valid_to,
    )


def load_graph(db: Session, company_id: int, on: Optional[date] = None, all_dates: bool = False) -> Graph:
    """The lines valid on `on` (default today), or every line with all_dates. One query."""

    query = db.query(
        BomLine.id, BomLine.parent_product_id, BomLine.component_product_id, BomLine.quantity_per,
        BomLine.scrap_rate, BomLine.valid_from, BomLine.valid_to,
    ).filter(BomLine.company_id == company_id)

    if not all_dates:
        query = query.filter(active_filter(on))

    return Graph(_edge(row) for row in query.order_by(BomLine.id))


# ============================================================
# DEPENDENT DEMAND
# ============================================================

def daily_demands(db: Session, company_id: int, product_ids: Iterable[int]) -> Dict[int, float]:
    """products.daily_demand (independent planning demand) for these products."""

    ids, result = sorted(set(product_ids)), {}

    for start in range(0, len(ids), BATCH):
        result.update(
            (pid, float(demand or 0))
            for pid, demand in db.query(Product.id, Product.daily_demand).filter(
                Product.company_id == company_id, Product.id.in_(ids[start:start + BATCH])
            )
        )

    return result


def dependent_demand(graph: Graph, own: Dict[int, float]) -> Dict[int, float]:
    """
    product_id -> dependent daily demand (only products that have some).

    total(p) = own(p) + sum over parents q of total(q) x gross(q, p)
    dependent(p) = total(p) - own(p)
    """

    total, dependent = {}, {}

    for node in graph.topological():
        from_parents = sum(total.get(e.parent_id, 0.0) * e.gross_f for e in graph.parents.get(node, ()))
        total[node] = own.get(node, 0.0) + from_parents

        if from_parents > 0:
            dependent[node] = from_parents

    return dependent


# ============================================================
# STOCK OF COMPONENTS
# ============================================================

def available_stock(
    db: Session, company_id: int, product_ids: Iterable[int], location_id: Optional[int] = None,
) -> Dict[int, float]:
    """
    Available stock (on hand - reserved, expired lots left out) per product,
    for the network or one location. Two queries, whatever the number of products.
    """

    from core import lots  # lots -> models only; imported here to keep this module light

    ids = sorted(set(product_ids))
    on_hand, reserved = defaultdict(float), defaultdict(float)
    expired = defaultdict(float)

    for start in range(0, len(ids), BATCH):
        query = db.query(
            InventoryLevel.product_id, func.sum(InventoryLevel.on_hand), func.sum(InventoryLevel.reserved)
        ).filter(InventoryLevel.company_id == company_id, InventoryLevel.product_id.in_(ids[start:start + BATCH]))

        if location_id is not None:
            query = query.filter(InventoryLevel.location_id == location_id)

        for pid, hand, held in query.group_by(InventoryLevel.product_id):
            on_hand[pid] += float(hand or 0)
            reserved[pid] += float(held or 0)

    wanted = set(ids)

    for (pid, loc), qty in lots.expired_by_level(db, company_id).items():
        if pid in wanted and (location_id is None or loc == location_id):
            expired[pid] += float(qty)

    return {pid: max(on_hand[pid] - expired[pid] - reserved[pid], 0.0) for pid in ids}


# ============================================================
# WRITES
# ============================================================

def lock(db: Session, company_id: int) -> None:
    """Serialise BOM writes of one company until the transaction ends (PostgreSQL)."""

    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:ns, :company)"), {"ns": LOCK_NAMESPACE, "company": company_id})


def _overlaps(a_from, a_to, b_from, b_to) -> bool:
    return (a_from is None or b_to is None or a_from <= b_to) and (b_from is None or a_to is None or b_from <= a_to)


def _check_window(valid_from, valid_to) -> None:
    if valid_from is not None and valid_to is not None and valid_to < valid_from:
        raise ValueError("valid_to cannot be before valid_from.")


def _check_quantities(quantity_per, scrap_rate) -> Tuple[Decimal, Decimal]:
    quantity, scrap = q4(quantity_per), q4(scrap_rate if scrap_rate is not None else ZERO)

    if quantity is None or quantity <= ZERO:
        raise ValueError("quantity_per must be greater than zero.")

    if scrap < ZERO or scrap >= ONE:
        raise ValueError("scrap_rate must be at least 0 and below 1 (e.g. 0.02 for 2%).")

    return quantity, scrap


def can_have_bom(product: Product) -> bool:
    return (product.product_type or "RESALE") in MAKE_TYPES


def _parent_type_error(product: Product) -> str:
    return (
        f"{product.product_code} is {product.product_type or 'RESALE'}; only FINISHED and COMPONENT products "
        "have a bill of materials. Change its product type first."
    )


def structure_problem(graph: Graph, codes: Dict[int, str], parent_id: int, component_id: int) -> Optional[str]:
    """
    Why the line parent -> component cannot be added to `graph` (every line of
    the company, all dates): a cycle or too many levels. None when it can.
    """

    if parent_id == component_id:
        return f"{codes.get(parent_id, parent_id)} cannot be a component of itself."

    loop = graph.path(component_id, parent_id)

    if loop is not None:
        chain = " -> ".join(str(codes.get(n, n)) for n in [parent_id, *loop])
        return f"This line would create a cycle: {chain}."

    depth = graph.height_above(parent_id) + 1 + graph.height_below(component_id)

    if depth > MAX_DEPTH:
        return f"This line would make the bill of materials {depth} levels deep (maximum {MAX_DEPTH})."

    return None


def _product(db: Session, company_id: int, product_id: int) -> Product:
    product = db.query(Product).filter(Product.id == product_id, Product.company_id == company_id).first()

    if product is None:
        raise NotFoundError("Product not found.")

    return product


def _codes(db: Session, company_id: int, ids: Iterable[int]) -> Dict[int, str]:
    ids = sorted(set(ids))
    result = {}

    for start in range(0, len(ids), BATCH):
        result.update(
            db.query(Product.id, Product.product_code)
            .filter(Product.company_id == company_id, Product.id.in_(ids[start:start + BATCH]))
            .all()
        )

    return result


def _check_no_overlap(db, company_id, parent_id, component_id, valid_from, valid_to, exclude_id=None) -> None:
    query = db.query(BomLine).filter(
        BomLine.company_id == company_id,
        BomLine.parent_product_id == parent_id,
        BomLine.component_product_id == component_id,
    )

    if exclude_id is not None:
        query = query.filter(BomLine.id != exclude_id)

    for other in query:
        if _overlaps(valid_from, valid_to, other.valid_from, other.valid_to):
            raise ConflictError(
                "This component is already on this bill of materials for an overlapping validity period "
                f"(line {other.id}). Change its dates or update it instead."
            )


def get_line(db: Session, company_id: int, line_id: int) -> BomLine:
    line = db.query(BomLine).filter(BomLine.id == line_id, BomLine.company_id == company_id).first()

    if line is None:
        raise NotFoundError("Bill of materials line not found.")

    return line


def create_line(db: Session, company_id: int, data: dict) -> BomLine:
    """A new line. 404 for unknown products, 409 for type, overlap, cycle or depth. Does not commit."""

    parent = _product(db, company_id, data["parent_product_id"])
    component = _product(db, company_id, data["component_product_id"])
    quantity, scrap = _check_quantities(data.get("quantity_per"), data.get("scrap_rate"))
    _check_window(data.get("valid_from"), data.get("valid_to"))

    if not can_have_bom(parent):
        raise ConflictError(_parent_type_error(parent))

    lock(db, company_id)
    graph = load_graph(db, company_id, all_dates=True)
    problem = structure_problem(
        graph, _codes(db, company_id, graph.nodes | {parent.id, component.id}), parent.id, component.id
    )

    if problem:
        raise ConflictError(problem)

    _check_no_overlap(db, company_id, parent.id, component.id, data.get("valid_from"), data.get("valid_to"))

    line = BomLine(
        company_id=company_id, parent_product_id=parent.id, component_product_id=component.id,
        quantity_per=quantity, scrap_rate=scrap, valid_from=data.get("valid_from"), valid_to=data.get("valid_to"),
    )
    db.add(line)
    db.flush()
    return line


def update_line(db: Session, company_id: int, line_id: int, changes: dict) -> BomLine:
    """Quantity, scrap and validity only: the parent and component of a line never change."""

    lock(db, company_id)
    line = get_line(db, company_id, line_id)

    quantity, scrap = _check_quantities(
        changes.get("quantity_per", line.quantity_per), changes.get("scrap_rate", line.scrap_rate)
    )
    valid_from = changes.get("valid_from", line.valid_from)
    valid_to = changes.get("valid_to", line.valid_to)
    _check_window(valid_from, valid_to)

    if "valid_from" in changes or "valid_to" in changes:
        _check_no_overlap(
            db, company_id, line.parent_product_id, line.component_product_id, valid_from, valid_to, exclude_id=line.id
        )

    line.quantity_per, line.scrap_rate = quantity, scrap
    line.valid_from, line.valid_to = valid_from, valid_to
    db.flush()
    return line


def delete_line(db: Session, company_id: int, line_id: int) -> None:
    lock(db, company_id)
    db.delete(get_line(db, company_id, line_id))
    db.flush()


def bulk_upsert(db: Session, company_id: int, items: Sequence[dict], update_existing: bool = True) -> Tuple[int, int, List[str]]:
    """
    Import lines by product codes, all or nothing. A row matches an existing
    line with the same parent, component and valid_from (updated when
    update_existing), otherwise it is a new line. Every row is checked: codes,
    parent type, quantities, validity, overlaps (within the file and with
    existing lines) and cycles / depth (rows added in file order).

    Returns (created, updated, errors); nothing is written when errors.
    """

    lock(db, company_id)
    codes = {p.product_code: p for p in db.query(Product).filter(Product.company_id == company_id)}
    graph = load_graph(db, company_id, all_dates=True)
    existing = defaultdict(list)

    for line in db.query(BomLine).filter(BomLine.company_id == company_id):
        existing[(line.parent_product_id, line.component_product_id)].append(line)

    id_codes = {p.id: code for code, p in codes.items()}
    errors, plan = [], []
    timelines = defaultdict(list)

    for index, item in enumerate(items, start=1):
        parent, component = codes.get(item["parent_code"]), codes.get(item["component_code"])
        row_errors = []

        if parent is None:
            row_errors.append(f"Row {index}: parent product '{item['parent_code']}' does not exist.")

        if component is None:
            row_errors.append(f"Row {index}: component product '{item['component_code']}' does not exist.")

        try:
            quantity, scrap = _check_quantities(item.get("quantity_per"), item.get("scrap_rate"))
            _check_window(item.get("valid_from"), item.get("valid_to"))
        except ValueError as exc:
            row_errors.append(f"Row {index}: {exc}")

        if parent is not None and not can_have_bom(parent):
            row_errors.append(f"Row {index}: {_parent_type_error(parent)}")

        if row_errors or parent is None or component is None:
            errors.extend(row_errors)
            continue

        key = (parent.id, component.id)
        match = next((m for m in existing[key] if m.valid_from == item.get("valid_from")), None)

        if match is not None and not update_existing:
            errors.append(f"Row {index}: {item['parent_code']} already has {item['component_code']} from that date.")
            continue

        if not any(e.component_id == component.id for e in graph.children.get(parent.id, ())):
            # A new parent -> component link: check the structure as it is so far.
            problem = structure_problem(graph, id_codes, parent.id, component.id)

            if problem:
                errors.append(f"Row {index}: {problem}")
                continue

            graph.add(Edge(0, parent.id, component.id, quantity, scrap, gross_quantity(quantity, scrap), None, None))

        timelines[key].append((index, item.get("valid_from"), item.get("valid_to"), match))
        plan.append((item, parent, component, quantity, scrap, match))

    for key, incoming in timelines.items():
        replaced = {m.id for _, _, _, m in incoming if m is not None}
        windows = [(f"line {o.id}", o.valid_from, o.valid_to) for o in existing[key] if o.id not in replaced]
        windows += [(f"row {i}", f, t) for i, f, t, _ in incoming]

        for a in range(len(windows)):
            for b in range(a + 1, len(windows)):
                if _overlaps(windows[a][1], windows[a][2], windows[b][1], windows[b][2]):
                    errors.append(
                        f"{windows[b][0].capitalize()}: validity overlaps {windows[a][0]} for the same parent and component."
                    )

    if errors:
        return 0, 0, errors

    created = updated = 0

    for item, parent, component, quantity, scrap, match in plan:
        if match is None:
            db.add(BomLine(
                company_id=company_id, parent_product_id=parent.id, component_product_id=component.id,
                quantity_per=quantity, scrap_rate=scrap, valid_from=item.get("valid_from"), valid_to=item.get("valid_to"),
            ))
            created += 1
        else:
            match.quantity_per, match.scrap_rate, match.valid_to = quantity, scrap, item.get("valid_to")
            updated += 1

    db.flush()
    return created, updated, []


# ============================================================
# PRODUCT GUARDS (used by the products API)
# ============================================================

def has_lines(db: Session, company_id: int, product_id: int) -> bool:
    """True when the product is on any BOM line, as parent or component."""

    return db.query(BomLine.id).filter(
        BomLine.company_id == company_id,
        or_(BomLine.parent_product_id == product_id, BomLine.component_product_id == product_id),
    ).first() is not None


def used_as_component(db: Session, company_id: int, product_id: int) -> int:
    """Number of parents whose bill of materials uses this product."""

    return db.query(func.count(func.distinct(BomLine.parent_product_id))).filter(
        BomLine.company_id == company_id, BomLine.component_product_id == product_id
    ).scalar() or 0


def parents_with_bom(db: Session, company_id: int, product_ids: Optional[Iterable[int]] = None) -> set:
    query = db.query(BomLine.parent_product_id).filter(BomLine.company_id == company_id).distinct()
    found = {pid for (pid,) in query}
    return found if product_ids is None else found & set(product_ids)


def type_change_error(product: Product, new_type: Optional[str], has_bom: bool) -> Optional[str]:
    """A product with a bill of materials must stay FINISHED or COMPONENT."""

    if new_type is not None and has_bom and new_type not in MAKE_TYPES:
        return (
            f"{product.product_code} has a bill of materials, so it must stay FINISHED or COMPONENT. "
            "Delete its BOM lines first."
        )

    return None


def delete_bom_of(db: Session, company_id: int, product_id: int) -> None:
    """The product's own lines (as parent), when the product itself is deleted."""

    lock(db, company_id)
    db.query(BomLine).filter(BomLine.company_id == company_id, BomLine.parent_product_id == product_id).delete(
        synchronize_session=False
    )


# ============================================================
# OUTPUT
# ============================================================

def lines_out(db: Session, company_id: int, rows: List[BomLine], on: Optional[date] = None) -> List[dict]:
    """API rows with product codes and the gross quantity: one product query for the page."""

    ids = sorted({r.parent_product_id for r in rows} | {r.component_product_id for r in rows})
    products = {}

    for start in range(0, len(ids), BATCH):
        chunk = ids[start:start + BATCH]
        products.update(
            (p.id, p) for p in db.query(Product).filter(Product.company_id == company_id, Product.id.in_(chunk))
        )

    out = []

    for r in rows:
        parent, component = products.get(r.parent_product_id), products.get(r.component_product_id)
        out.append({
            "id": r.id,
            "parent_product_id": r.parent_product_id,
            "parent_code": parent.product_code if parent else "",
            "parent_name": parent.name if parent else "",
            "component_product_id": r.component_product_id,
            "component_code": component.product_code if component else "",
            "component_name": component.name if component else "",
            "component_type": component.product_type if component else "",
            "component_uom": component.base_uom if component else "",
            "quantity_per": q4(r.quantity_per),
            "scrap_rate": q4(r.scrap_rate),
            "gross_quantity": q_factor(gross_quantity(r.quantity_per, r.scrap_rate)),
            "valid_from": r.valid_from,
            "valid_to": r.valid_to,
            "is_active": is_active(r, on),
            "updated_at": r.updated_at,
        })

    return out
