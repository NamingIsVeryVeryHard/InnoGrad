from app.submissions.achievement_identity import achievement_key


def test_paper_uses_doi_resolver_links_and_rejects_conflicting_identifiers() -> None:
    key = achievement_key("paper", {"doi": "10.1234/Example(1)"})
    assert key is not None
    assert achievement_key("paper", {"doi": " DOI：10.1234/example(1) "}) == key
    assert (
        achievement_key(
            "paper",
            {"article_url": "https://dx.doi.org/10.1234/EXAMPLE(1)?view=pdf#p1"},
        )
        == key
    )
    assert (
        achievement_key(
            "paper",
            {
                "doi": "10.1234/other",
                "article_url": "https://doi.org/10.1234/example(1)",
            },
        )
        is None
    )
    assert achievement_key("paper", {"title": "同名", "doi": "待补录"}) is None
    assert achievement_key("paper", {"article_url": "https://example.org/"}) is None
    assert achievement_key("paper", {"doi": "10.1234/example(2)"}) != key


def test_official_numbers_are_scoped_by_kind_and_preserve_separators() -> None:
    software = achievement_key(
        "software_copyright", {"registration_number": "2026SR001"}
    )
    patent = achievement_key("patent", {"application_number": " 2026sr001 "})
    assert software and patent and software != patent
    assert achievement_key("patent", {"application_number": "2026SR001"}) == patent
    assert achievement_key("patent", {"application_number": "2026SR0.01"}) != patent
    assert (
        achievement_key("patent", {"title": "同名", "application_number": ""}) is None
    )
    assert achievement_key("software_copyright", {"software_name": "同名"}) is None
    assert achievement_key("annual", {"title": "同名", "doi": "10.1234/paper"}) is None


def test_project_stage_and_project_number_both_identify_a_result() -> None:
    stage = {"research_project_key": "a" * 64, "project_number": "P1"}
    key = achievement_key("research_project", stage)
    assert key is not None
    assert achievement_key("research_project", {**stage, "project_number": "P2"}) != key
    assert (
        achievement_key("research_project", {**stage, "research_project_key": "b" * 64})
        != key
    )
    assert achievement_key("research_project", {"project_number": "P1"}) is None
