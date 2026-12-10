import pytest

from test_dsh_teacher_mcp import call


@pytest.mark.parametrize("tool", [
    "list_papers",
    "list_software_copyrights",
    "list_research_projects",
    "list_competitions",
    "list_academic_exchanges",
    "list_scholarships",
])
def test_teacher_list_page_size(app_env, tool):
    _, clients, _ = app_env
    teacher = clients["teacher"]
    teacher.headers["Authorization"] = "Bearer " + teacher.cookies["session"]

    for size in (1, 50, 100):
        result = call(teacher, tool, {"page_size": size})
        assert result["pagination"]["page_size"] == size

    for size in (0, 101):
        result = call(teacher, tool, {"page_size": size}, is_error=True)
        assert result["code"] == "INVALID_ARGUMENTS"
        assert [issue["field"] for issue in result["issues"]] == ["page_size"]
