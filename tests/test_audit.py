import re

from covedataprotection_mcp.tools import generated as g
from covedataprotection_mcp.tools.generated_ops import OPS

BY = {o["name"]: o for o in OPS}


def test_withheld_reads_are_not_registered():
    for n in ("enumerate_end_customer_prices", "enumerate_custom_columns",
              "get_account_custom_column_values", "get_custom_column_info_by_id"):
        assert BY["covedataprotection_" + n]["cls"] == "restricted_read"


def test_all_untested_and_drop_pattern():
    assert g.UNTESTED is True
    assert g.DROP_PATTERN.search("endCustomerPrice") and g.DROP_PATTERN.search("custom_column_value")
    assert not g.DROP_PATTERN.search("partnerId")


def test_read_methods_are_reads():
    for o in OPS:
        if o["cls"] == "read":
            # a read is a lookup: it never carries a change verb
            assert not re.match(r"/jsonrpc/(Add|Modify|Set|Update|Remove|Delete|Enable|Disable|Register|Reset|Accept|Decline|Send|Change|Control|Perform|Relocate|Return|Create)", o["path"]), o["path"]
