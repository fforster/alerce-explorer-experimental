from src.services.classifiers import tidy_classifiers


def test_tidy_dedupes_by_name_and_merges_classes():
    raw = [
        {"classifier_name": "lc_classifier", "classifier_version": "v1",
         "classes": ["SN", "AGN"]},
        {"classifier_name": "lc_classifier", "classifier_version": "v2",
         "classes": ["AGN", "VS"]},
    ]
    out = tidy_classifiers(raw, "ztf")
    assert len(out) == 1
    assert out[0]["classifier_name"] == "lc_classifier"
    assert out[0]["classes"] == ["SN", "AGN", "VS"]
    # Versions are collected in input order; latest is the lex-max so the
    # "Latest" dropdown option resolves to the same string regardless of
    # ordering quirks upstream.
    assert out[0]["versions"] == ["v1", "v2"]
    assert out[0]["latest_version"] == "v2"


def test_tidy_latest_version_is_lex_max():
    """Lex-max picks the highest version in N.N.N space — works for the
    versions actually returned by ALeRCE in practice (e.g. 1.0.0 < 1.0.4)."""
    raw = [
        {"classifier_name": "stamp_classifier", "classifier_version": "1.0.4",
         "classes": ["bogus"]},
        {"classifier_name": "stamp_classifier", "classifier_version": "1.0.0",
         "classes": ["bogus"]},
    ]
    out = tidy_classifiers(raw, "ztf")
    assert out[0]["latest_version"] == "1.0.4"
    assert set(out[0]["versions"]) == {"1.0.0", "1.0.4"}


def test_tidy_no_version_field_yields_none_latest():
    raw = [{"classifier_name": "lc_classifier_top", "classes": []}]
    out = tidy_classifiers(raw, "lsst")
    assert out[0]["versions"] == []
    assert out[0]["latest_version"] is None


def test_tidy_sorts_by_priority():
    raw = [
        {"classifier_name": "stamp_classifier", "classes": []},
        {"classifier_name": "lc_classifier", "classes": []},
    ]
    out = tidy_classifiers(raw, "ztf")
    assert [e["classifier_name"] for e in out] == ["lc_classifier", "stamp_classifier"]


def test_tidy_accepts_dict_wrapper():
    raw = {"classifiers": [{"classifier_name": "lc_classifier_top", "classes": ["SN"]}]}
    out = tidy_classifiers(raw, "lsst")
    assert out[0]["classifier_name"] == "lc_classifier_top"


def test_tidy_formats_display_name():
    raw = [{"classifier_name": "lc_classifier_top", "classes": []}]
    out = tidy_classifiers(raw, "lsst")
    assert out[0]["formatted_name"] == "lc classifier top"


def test_tidy_filters_the_shared_list_by_survey():
    """The multisurvey endpoint is not server-filtered; both surveys' rows arrive."""
    raw = [
        {"classifier_name": "stamp_classifier_rubin_beta", "classes": [], "survey_id": 1},
        {"classifier_name": "lc_classifier_BHRF_forced_phot", "classes": [], "survey_id": 0},
    ]
    assert [e["classifier_name"] for e in tidy_classifiers(raw, "lsst")] == [
        "stamp_classifier_rubin_beta"
    ]
    assert [e["classifier_name"] for e in tidy_classifiers(raw, "ztf")] == [
        "lc_classifier_BHRF_forced_phot"
    ]


def test_tidy_keeps_rows_without_survey_id():
    """The legacy payload carries no `survey_id`, and legacy entries are tidied
    by this same function — a strict filter would drop all of them."""
    raw = [{"classifier_name": "stamp_classifier_rubin_beta", "classes": ["SN"]}]
    assert len(tidy_classifiers(raw, "lsst")) == 1


def test_branch_classifiers_are_kept_out_of_the_search_dropdown():
    raw = [
        {"classifier_name": "lc_classifier_BHRF_forced_phot", "classes": ["SNIa"]},
        {"classifier_name": "lc_classifier_BHRF_forced_phot_top", "classes": ["Transient"]},
        {"classifier_name": "lc_classifier_BHRF_forced_phot_transient", "classes": ["SNIa"]},
        {"classifier_name": "lc_classifier_periodic", "classes": ["RRLab"]},
        {"classifier_name": "lc_classifier_stochastic", "classes": ["QSO"]},
    ]
    assert [e["classifier_name"] for e in tidy_classifiers(raw, "ztf")] == [
        "lc_classifier_BHRF_forced_phot",
        "lc_classifier_BHRF_forced_phot_top",
    ]
