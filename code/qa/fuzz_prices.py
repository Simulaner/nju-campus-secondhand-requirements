"""Exercise only the local search form with generated price pairs."""
import sys
from collections import Counter

import hypothesis
from hypothesis import given, settings, strategies as st

from local_app import isolated_app


def run():
    from qiwu.market.forms import SearchForm

    def check(low, high):
        form = SearchForm({"min_price": low, "max_price": high})
        valid = form.is_valid()
        counts["accepted" if valid else "rejected"] += 1
        if valid:
            lower, upper = (form.cleaned_data[k] for k in ("min_price", "max_price"))
            assert lower is None or upper is None or lower <= upper
        return valid

    counts = Counter()
    if len(sys.argv) == 3:
        print("replay", repr(sys.argv[1:]), "valid =", check(*sys.argv[1:]))
        return
    if len(sys.argv) != 1:
        raise SystemExit("usage: fuzz_prices.py [LOW HIGH]")
    price = st.one_of(
        st.sampled_from(["", "0", "-1", "0.01", "0.001", "99999999.99", "100000000", "abc"]),
        st.integers(-100, 10000).map(str),
        st.text(alphabet="0123456789 .+-元", max_size=16),
    )

    @settings(max_examples=1000, derandomize=True, database=None, deadline=None)
    @given(price, price)
    def exercise(low, high):
        check(low, high)

    exercise()
    print("examples:", sum(counts.values()), dict(counts))


if __name__ == "__main__":
    print("Hypothesis", hypothesis.__version__)
    with isolated_app():
        run()
