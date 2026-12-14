"""Compare two pure Django predicates with their requirements using Z3."""
import ast
import inspect
import operator
import textwrap

import z3

from local_app import isolated_app


def translate(function, terms):
    """Read the actual return expression. Reject anything outside this small grammar."""
    source, first = inspect.getsourcelines(function)
    tree = ast.parse(textwrap.dedent("".join(source))).body[0]
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Return):
        raise ValueError("Expected exactly one return statement")
    expr = tree.body[0].value
    print(f"{function.__qualname__} L{first + expr.lineno - 1}: {ast.unparse(expr)}")

    def convert(node):
        if isinstance(node, ast.BoolOp):
            combine = {ast.And: z3.And, ast.Or: z3.Or}[type(node.op)]
            return combine(*(convert(child) for child in node.values))
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            compare = {ast.Eq: operator.eq, ast.GtE: operator.ge, ast.Gt: operator.gt,
                       ast.Lt: operator.lt, ast.LtE: operator.le, ast.NotEq: operator.ne}
            return compare[type(node.ops[0])](convert(node.left), convert(node.comparators[0]))
        return terms[ast.unparse(node)]

    return convert(expr)


def check(name, actual, expected, constraints):
    solver = z3.Solver()
    solver.add(*constraints)
    if solver.check() != z3.sat:
        raise ValueError("Empty domain")
    solver.add(actual != expected)
    result = solver.check()
    print(f"{name}: implementation != specification -> {result}")
    if result == z3.sat:
        print("counterexample:", solver.model())
    return result == z3.unsat


def verify():
    from qiwu.market.models import ProductStatus, Reservation, ReservationStatus
    from qiwu.market.reservations import handover_is_open

    state, item = z3.Strings("reservation product")
    delta = z3.Int("microseconds_after_deadline")
    buyer, seller = z3.Bools("buyer_active seller_active")
    terms = {
        "self.status": state, "self.expires_at": 0, "now": delta,
        "reservation.status": state, "reservation.product.status": item,
        "reservation.buyer.is_active": buyer, "reservation.seller.is_active": seller,
    }
    for enum in (ReservationStatus, ProductStatus):
        terms.update({f"{enum.__name__}.{entry.name}": entry.value for entry in enum})
    states = z3.Or([state == s for s in ReservationStatus.values])
    products = z3.Or([item == s for s in ProductStatus.values])
    expiry = check("REQ-018", translate(Reservation.pending_expired, terms),
                   z3.And(state == "pending", delta >= 0), [states])
    handover = check("Handover eligibility", translate(handover_is_open, terms),
                     z3.And(state == "accepted", item == "reserved", buyer, seller),
                     [states, products])
    return expiry and handover


if __name__ == "__main__":
    print("Z3", z3.get_version_string())
    with isolated_app():
        raise SystemExit(0 if verify() else 1)
