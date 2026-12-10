import pytest
from pydantic import ValidationError

from app.teacher_agent.contract import validate_query_spec


@pytest.mark.parametrize("domain", ["paper", "scholarship"])
@pytest.mark.parametrize("page_size", [1, 50, 100], ids=["PAGE-02", "PAGE-03", "PAGE-04"])
def test_valid_page_size(domain, page_size):
    query = validate_query_spec({"domain": domain, "operation": "list", "page_size": page_size})
    assert query.page_size == page_size


@pytest.mark.parametrize("domain", ["paper", "scholarship"])
@pytest.mark.parametrize(
    ("page_size", "error_type"),
    [(0, "greater_than_equal"), (101, "less_than_equal")],
    ids=["PAGE-01", "PAGE-05"],
)
def test_invalid_page_size(domain, page_size, error_type):
    with pytest.raises(ValidationError) as caught:
        validate_query_spec({"domain": domain, "operation": "list", "page_size": page_size})
    issue, = caught.value.errors()
    assert issue["loc"][-1] == "page_size"
    assert issue["type"] == error_type
