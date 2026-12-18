from app.teacher_agent.achievements import ACHIEVEMENT_TOOLS


def test_competition_projection_preserves_date_and_integer_rules() -> None:
    category = ACHIEVEMENT_TOOLS["list_competitions"]
    assert category.project({"award_date": " 2024-2-9 ", "team_size": 0}) == {
        "title": "竞赛与获奖",
        "award_date": "2024-02-09",
        "team_size": 0,
    }
    assert category.project(
        {"award_date": "2025-02-29", "team_size": True, "organizer": 1}
    ) == {
        "title": "竞赛与获奖",
        "award_date": None,
    }


def test_copyright_projection_accepts_only_complete_string_lists() -> None:
    category = ACHIEVEMENT_TOOLS["list_software_copyrights"]
    for names in ([], ["A", "B"]):
        assert (
            category.project({"copyright_holders": names})["copyright_holders"] == names
        )
    assert category.project({"title": "Backup", "copyright_holders": ["A", 1]}) == {
        "title": "Backup",
        "registration_date": None,
    }
