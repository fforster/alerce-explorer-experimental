import pytest

from src.services.survey_config import SC


def test_sc_returns_correct_survey():
    assert SC("lsst").name == "lsst"
    assert SC("ztf").name == "ztf"


def test_sc_unknown_survey_raises():
    with pytest.raises(ValueError):
        SC("panstarrs")


def test_ztf_extra_params_remaps_field_names():
    out = SC("ztf").extra_params({
        "survey": "ztf",
        "class_name": "SN",
        "n_det": 5,
        "probability": 0.9,
    })
    assert "class" in out and out["class"] == "SN"
    assert "ndet" in out and out["ndet"] == 5
    assert "survey" not in out
    assert out["ranking"] == 1
    assert out["probability"] == 0.9


def test_ztf_extra_params_drops_classifier_version():
    # ZTF's /objects endpoint silently returns zero rows when given a
    # classifier_version (the form's "Latest" resolves lc_classifier to a
    # concrete version) instead of ignoring the unknown filter — so we must
    # strip it. LSST keeps it (see test below).
    out = SC("ztf").extra_params({
        "classifier": "lc_classifier",
        "classifier_version": "hierarchical_random_forest_1.0.0",
    })
    assert "classifier_version" not in out
    assert out["classifier"] == "lc_classifier"


def test_ztf_extra_params_sorts_by_probability_desc():
    out = SC("ztf").extra_params({})
    assert out["order_by"] == "probability"
    assert out["order_mode"] == "DESC"


def test_lsst_extra_params_passthrough_and_drops_none():
    out = SC("lsst").extra_params({
        "class_name": "AGN",
        "n_det": 10,
        "probability": None,
    })
    assert out == {
        "class_name": "AGN",
        "n_det": 10,
        "survey": "lsst",
        "order_by": "probability",
        "order_mode": "DESC",
    }


def test_band_sets_differ():
    assert SC("lsst").bands == ("u", "g", "r", "i", "z", "y")
    assert SC("ztf").bands == ("g", "r", "i")


def test_fp_url_builders():
    assert "forced-photometry" in SC("lsst").fp_url("170226393632735260")
    assert "oid=170226393632735260" in SC("lsst").fp_url("170226393632735260")
    ztf_url = SC("ztf").fp_url("ZTF21abc")
    assert "v2/lightcurve/lightcurve/ZTF21abc" in ztf_url
    assert "survey_id=ztf" in ztf_url


def test_extinction_coefficients_match_fitzpatrick():
    assert SC("lsst").extinction_r["r"] == pytest.approx(2.273)
    assert SC("ztf").extinction_r["g"] == pytest.approx(3.237)


def test_both_surveys_share_the_multisurvey_classifier_list():
    """ZTF's classifier list is NOT api_base + path — api_base is still legacy."""
    assert SC("ztf").classifiers_url() == SC("lsst").classifiers_url()
    assert "api-lsst.alerce.online" in SC("ztf").classifiers_url()
    # The legacy host must still back ZTF object search.
    assert SC("ztf").objects_url().startswith("https://api.alerce.online/ztf/v1/")


def test_ztf_probabilities_come_from_the_multisurvey_db():
    """The ZTF19abluyxo bug: the legacy DB has no BHRF row for old objects."""
    url = SC("ztf").prob_url("ZTF19abluyxo")
    assert url == (
        "https://api-lsst.alerce.online/probability_api/probability"
        "?survey_id=ztf&oid=ZTF19abluyxo"
    )


def test_owns_classifier_row_separates_the_shared_list():
    ztf, lsst = SC("ztf"), SC("lsst")
    bhrf = {"classifier_name": "lc_classifier_BHRF_forced_phot", "survey_id": 0}
    rubin = {"classifier_name": "stamp_classifier_rubin_beta", "survey_id": 1}
    assert ztf.owns_classifier_row(bhrf) and not lsst.owns_classifier_row(bhrf)
    assert lsst.owns_classifier_row(rubin) and not ztf.owns_classifier_row(rubin)


def test_owns_classifier_row_accepts_string_and_name_forms():
    assert SC("lsst").owns_classifier_row({"survey_id": "1"})
    assert SC("lsst").owns_classifier_row({"survey_id": "LSST"})
    assert SC("ztf").owns_classifier_row({"survey_id": "ztf"})
    assert not SC("ztf").owns_classifier_row({"survey_id": "lsst"})


def test_owns_classifier_row_keeps_rows_without_survey_id():
    """The legacy ZTF payload has no `survey_id` and goes through the same
    tidy_classifiers; a strict filter would drop every legacy entry."""
    for survey in ("ztf", "lsst"):
        assert SC(survey).owns_classifier_row({"classifier_name": "x"})


# --- taxonomy-branch suppression --------------------------------------------

def test_branch_classifiers_are_hidden_for_both_families():
    from src.services.survey_config import is_hidden_classifier

    for family in ("lc_classifier_BHRF_forced_phot", "lc_classifier"):
        for branch in ("periodic", "stochastic", "transient"):
            assert is_hidden_classifier(f"{family}_{branch}")


def test_top_and_final_classifiers_are_not_hidden():
    """`final = top x branch`, so top and final together already say
    everything a branch radar could; those two must survive."""
    from src.services.survey_config import is_hidden_classifier

    for name in (
        "lc_classifier_BHRF_forced_phot",
        "lc_classifier_BHRF_forced_phot_top",
        "lc_classifier",
        "lc_classifier_top",
        "stamp_classifier",
        "stamp_classifier_2025_beta",
        "LC_classifier_ATAT_forced_phot(beta)",
        "stamp_classifier_rubin_beta_20260421",
        "stamp_sn_offnuclear_rubin_beta",
        None,
    ):
        assert not is_hidden_classifier(name)
