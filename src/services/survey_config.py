"""Survey abstraction — LSST and ZTF differ in API hosts, URL paths, field
names, and band sets. All survey-specific logic lives here; never branch on
the survey string in callers — extend this config instead.

Mirrors the SURVEY_CONFIG / SC() pattern from ../ALeRCE_explorer/alerce_explorer.html.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(frozen=True)
class SurveyConfig:
    name: str
    api_base: str  # trailing slash included
    # Full URL (no placeholders). NOT `api_base + path`: both surveys read their
    # classifier list from the multisurvey service, while ZTF's `api_base` still
    # points at the legacy host for `objects_path` / `object_path_template`.
    classifiers_url_template: str
    # Which rows of the (unfiltered) multisurvey classifier list belong to this
    # survey. The endpoint returns every survey's classifiers tagged with
    # `survey_id`; without this the LSST dropdown lists ZTF's classifiers too.
    # Several spellings are accepted because `survey_id` appears as an int here
    # and as a name ("lsst") on the object/probability endpoints. A row that
    # carries no `survey_id` at all is KEPT: the legacy ZTF classifier payload
    # has no such field and is tidied by the same function, and older recorded
    # fixtures predate the field too — dropping those rows empties the dropdown.
    classifier_survey_ids: tuple[Any, ...]
    objects_path: str
    object_path_template: str  # uses {oid}
    lightcurve_url_template: str  # full URL; uses {oid}
    # Forced-photometry URL. For LSST this is a dedicated endpoint that returns
    # a plain list of FP records. For ZTF it's the v2 lightcurve endpoint which
    # returns {detections, non_detections, forced_photometry} — we only read
    # the forced_photometry key. None if the survey doesn't expose FP.
    fp_url_template: str | None  # full URL; uses {oid}
    # Stamp URL template + per-type name mapping. `{identifier}` is the ZTF
    # candid or LSST measurement_id. `{stamp_type}` is the survey-specific
    # type name (see stamp_type_names). Returns gzip-FITS.
    stamp_url_template: str
    # Maps the logical stamp-type ("science", "template", "difference") to the
    # name the survey's stamp API expects.
    stamp_type_names: dict[str, str]
    # Returns a flat list of probability rows (one per class per classifier).
    prob_url_template: str  # full URL; uses {oid}
    bands: tuple[str, ...]
    default_classifier: str
    has_forced_phot: bool
    has_science_flux: bool
    # Features endpoint (ZTF only so far). Used to fetch `Multiband_period` for
    # the phase-folding button in the light curve panel. None means the survey
    # doesn't publish features via the REST API.
    features_url_template: str | None = None
    extinction_r: dict[str, float] = field(default_factory=dict)
    # Per-band effective wavelength (Ångström). Drives the multi-band Gaussian
    # Process overlay: the GP kernel correlates bands by how close their central
    # wavelengths are (an RBF over wavelength), so a band's shape can inform a
    # poorly-sampled neighbour. Shared across surveys by wavelength, so ZTF g
    # (~4746 Å) and LSST g (~4827 Å) come out strongly coupled in a cross-survey
    # joint fit. Approximate effective wavelengths from the survey filter curves.
    band_wavelengths: dict[str, float] = field(default_factory=dict)
    # Integer channel index handed to fastperiod (services/periodogram.py).
    # Every (survey, band) pair gets its OWN channel, which is the opposite of
    # what the GP overlay does with `band_wavelengths` above: the GP's kernel
    # axis IS wavelength, so pooling ZTF g onto LSST g is the point there,
    # whereas fastperiod's band index is just a per-channel constant and
    # amplitude — keeping the telescopes apart lets their zero-points and
    # systematics differ. fastperiod allows 0..15; codes must be GLOBALLY
    # unique across surveys (see _assert_band_codes_sane below).
    band_codes: dict[str, int] = field(default_factory=dict)
    # Fractional floor applied to DIFFERENCE-flux errors before a period
    # search, via fastperiod.error_floor(psfFluxErr, scienceFlux, eps): LSST
    # difference-imaging errors are underestimated at bright science flux and
    # the library's author recommends the correction for real LSST difference
    # photometry. None means "trust the quoted errors" — ZTF's e_flux derives
    # from a magnitude error and has not been validated against this floor.
    # Config rather than a survey branch, per the rule at the top of this file.
    diff_error_floor_eps: float | None = None
    extra_params: Callable[[dict[str, object]], dict[str, object]] = lambda p: p
    # Time scale of MJDs returned by this survey's API. LSST alerts carry
    # `midpointMjdTai` (atomic time, currently UTC + 37 s); ZTF MJDs are UTC.
    # Used by mjd→calendar-date conversion so the UI doesn't show TAI as UTC
    # (see community.lsst.org thread "Question about midpointMjdTai to UTC
    # conversion in recent Rubin alerts" — multiple brokers initially shipped
    # the unconverted TAI string).
    mjd_scale: str = "utc"
    # Nominal (unclipped) stamp cutout size in pixels, and the shape of the
    # detector plane the cutout is carved from — (x_limit, y_limit).
    #
    # These exist to recover where the alert actually sits inside a cutout that
    # was CLIPPED at a detector edge. ZTF stamps ship with no WCS at all, so a
    # clipped cutout is indistinguishable from a centred one by inspection: a
    # 48x63 ZTF stamp still has the source at the alert position, which is no
    # longer the geometric centre. Combined with the alert's `xpos`/`ypos` on
    # the detector (from the AVRO record) these two numbers pin down CRPIX
    # exactly — see services/stamp_center.py.
    #
    # None means "the survey's stamps carry a real WCS" (LSST), so CRPIX is read
    # from the header and no reconstruction is needed.
    stamp_full_size: int | None = None
    detector_shape: tuple[int, int] | None = None
    # Does a forced-photometry quality-flag list exist for this survey?
    # See services/fp_flags.py. LSST only today; a ZTF list would flip this
    # and need no other change.
    fp_flags_enabled: bool = False

    # LEGACY-DB BEGIN (delete through LEGACY-DB END) — the
    # pre-multisurvey ZTF classifier/probability database, read only when the
    # "Include legacy" checkbox is ticked. ZTF-only: LSST never had one, and
    # leaving these None is what makes the flag a no-op there with no survey
    # branch anywhere. See legacy_classifiers.py for the removal checklist.
    legacy_prob_url_template: str | None = None
    legacy_classifiers_url: str | None = None
    # LEGACY-DB END

    def classifiers_url(self) -> str:
        return self.classifiers_url_template

    def owns_classifier_row(self, row: dict[str, Any]) -> bool:
        """Does this classifier row belong to this survey?

        The multisurvey endpoint is not server-filtered, so an unfiltered list
        put ZTF's classifiers in the LSST dropdown. A row with no `survey_id`
        is kept — see the field's comment: the legacy payload has none.
        """
        sid = row.get("survey_id")
        if sid is None:
            return True
        if isinstance(sid, str):
            sid = sid.strip().lower()
        return sid in self.classifier_survey_ids

    def objects_url(self) -> str:
        return self.api_base + self.objects_path

    def object_url(self, oid: str) -> str:
        return self.api_base + self.object_path_template.format(oid=oid)

    def lightcurve_url(self, oid: str) -> str:
        return self.lightcurve_url_template.format(oid=oid)

    def fp_url(self, oid: str) -> str | None:
        if not self.fp_url_template:
            return None
        return self.fp_url_template.format(oid=oid)

    def stamp_url(self, *, oid: str, identifier: str, stamp_type: str) -> str:
        survey_type = self.stamp_type_names[stamp_type]
        return self.stamp_url_template.format(
            oid=oid, identifier=identifier, stamp_type=survey_type
        )

    def prob_url(self, oid: str) -> str:
        return self.prob_url_template.format(oid=oid)

    # LEGACY-DB BEGIN (delete through LEGACY-DB END)
    def legacy_prob_url(self, oid: str) -> str | None:
        if not self.legacy_prob_url_template:
            return None
        return self.legacy_prob_url_template.format(oid=oid)

    def has_legacy_db(self) -> bool:
        return self.legacy_prob_url_template is not None
    # LEGACY-DB END

    def features_url(self, oid: str) -> str | None:
        if not self.features_url_template:
            return None
        return self.features_url_template.format(oid=oid)


# Current TAI − UTC offset in seconds. Constant since 2017-01-01 (most recent
# leap second); next change will be announced by IERS. Bumping this is the
# only edit needed when a new leap second is introduced.
TAI_MINUS_UTC_SECONDS = 37


def _ztf_extra_params(params: dict[str, object]) -> dict[str, object]:
    """Strip Nones, rename fields, add ranking=1, sort by probability DESC.

    Matches the prototype's SURVEY_CONFIG.ztf.extraParams behavior.
    """
    out = {k: v for k, v in params.items() if v is not None and k != "survey"}
    # ZTF's /objects endpoint does NOT filter on classifier_version — passing
    # one (e.g. the form's "Latest" resolving lc_classifier to
    # "hierarchical_random_forest_1.0.0") silently returns ZERO rows instead of
    # ignoring the unknown filter. ZTF's classifiers endpoint reports a version
    # per classifier, but it's informational only; the classifier runs
    # deterministically off the features and isn't selectable by version (see
    # the note in object_list._normalize_ztf_row). Drop it so the search works.
    out.pop("classifier_version", None)
    if "class_name" in out:
        out["class"] = out.pop("class_name")
    if "n_det" in out:
        out["ndet"] = out.pop("n_det")
    out.setdefault("ranking", 1)
    out.setdefault("order_by", "probability")
    out.setdefault("order_mode", "DESC")
    return out


def _lsst_extra_params(params: dict[str, object]) -> dict[str, object]:
    out = {k: v for k, v in params.items() if v is not None}
    # The LSST list_objects endpoint expects survey as a query param and
    # already returns rows ordered by descending probability; we pass the
    # order hints anyway so behavior is explicit.
    out.setdefault("survey", "lsst")
    out.setdefault("order_by", "probability")
    out.setdefault("order_mode", "DESC")
    return out


# Taxonomy-branch classifiers hidden from every classifier menu.
#
# The hierarchical classifiers publish a top-level 3-class model, one
# conditional sub-model per branch, and the final flat model over every class.
# The branches are redundant by construction: `final = top x branch`, so the
# pair already on offer carries everything a branch radar could show, and three
# near-duplicate entries per family crowd both menus for nothing. (Checked on
# ZTF19abluyxo: final / (top * branch) == 1.0000 for every class, all three
# branches.)
#
# Matched by SUFFIX so one rule covers every family: the current
# lc_classifier_BHRF_forced_phot_* and the legacy lc_classifier_*. `_top` is
# deliberately NOT here — it is the 3-class summary and reads fine alone.
#
# This is a display rule, not a data one: the filters still work if a URL names
# a branch classifier directly, so an existing deep link keeps functioning.
HIDDEN_CLASSIFIER_SUFFIXES: tuple[str, ...] = (
    "_periodic",
    "_stochastic",
    "_transient",
)


def is_hidden_classifier(name: str | None) -> bool:
    """Is this a taxonomy-branch classifier we keep out of the menus?"""
    return bool(name) and name.endswith(HIDDEN_CLASSIFIER_SUFFIXES)


SURVEY_CONFIG: dict[str, SurveyConfig] = {
    "lsst": SurveyConfig(
        name="lsst",
        api_base="https://api-lsst.alerce.online/",
        # Both surveys read the SAME multisurvey classifier list; the rows are
        # separated by `classifier_survey_ids` below, not by the URL.
        classifiers_url_template=(
            "https://api-lsst.alerce.online/classifier_api/classifiers"
        ),
        classifier_survey_ids=(1, "1", "lsst"),
        objects_path="object_api/list_objects",
        object_path_template="object_api/object?survey_id=lsst&oid={oid}",
        lightcurve_url_template=(
            "https://api-lsst.alerce.online/lightcurve_api/lightcurve"
            "?survey_id=lsst&oid={oid}"
        ),
        fp_url_template=(
            "https://api-lsst.alerce.online/lightcurve_api/forced-photometry"
            "?survey_id=lsst&oid={oid}"
        ),
        stamp_url_template=(
            "https://api-lsst.alerce.online/stamps_api/stamp"
            "?survey_id=lsst&oid={oid}&measurement_id={identifier}"
            "&stamp_type={stamp_type}&file_format=fits&is_compressed=false"
        ),
        stamp_type_names={
            "science": "cutoutScience",
            "template": "cutoutTemplate",
            "difference": "cutoutDifference",
        },
        prob_url_template=(
            "https://api-lsst.alerce.online/probability_api/probability"
            "?survey_id=lsst&oid={oid}"
        ),
        fp_flags_enabled=True,
        bands=("u", "g", "r", "i", "z", "y"),
        default_classifier="stamp_classifier_rubin_beta_20260421",
        has_forced_phot=True,
        has_science_flux=True,
        extinction_r={
            "u": 4.145, "g": 3.237, "r": 2.273,
            "i": 1.684, "z": 1.323, "y": 1.088,
        },
        band_wavelengths={
            "u": 3671.0, "g": 4827.0, "r": 6223.0,
            "i": 7546.0, "z": 8691.0, "y": 9712.0,
        },
        band_codes={"u": 0, "g": 1, "r": 2, "i": 3, "z": 4, "y": 5},
        diff_error_floor_eps=0.02,
        extra_params=_lsst_extra_params,
        mjd_scale="tai",
    ),
    "ztf": SurveyConfig(
        name="ztf",
        api_base="https://api.alerce.online/ztf/v1/",
        # NOTE: ZTF object SEARCH still runs against the legacy `/objects`
        # endpoint (api_base) while this dropdown is built from the new
        # multisurvey list. Safe today only because every new-DB ZTF
        # classifier name also exists in the legacy DB. The day ALeRCE ships
        # a new-DB-only ZTF classifier, the dropdown will offer a name the
        # search silently returns zero rows for. Not legacy residue — this
        # outlives the "include legacy" toggle.
        # Both surveys read the SAME multisurvey classifier list; the rows are
        # separated by `classifier_survey_ids` below, not by the URL.
        classifiers_url_template=(
            "https://api-lsst.alerce.online/classifier_api/classifiers"
        ),
        classifier_survey_ids=(0, "0", "ztf"),
        objects_path="objects",
        object_path_template="objects/{oid}",
        lightcurve_url_template="https://api.alerce.online/ztf/v1/objects/{oid}/lightcurve",
        fp_url_template="https://api.alerce.online/v2/lightcurve/lightcurve/{oid}?survey_id=ztf",
        stamp_url_template=(
            "https://avro.alerce.online/get_stamp"
            "?oid={oid}&candid={identifier}&type={stamp_type}&format=fits"
        ),
        stamp_type_names={
            "science": "science",
            "template": "template",
            "difference": "difference",
        },
        prob_url_template=(
            "https://api-lsst.alerce.online/probability_api/probability"
            "?survey_id=ztf&oid={oid}"
        ),
        features_url_template="https://api.alerce.online/ztf/v1/objects/{oid}/features",
        bands=("g", "r", "i"),
        default_classifier="lc_classifier_BHRF_forced_phot",
        has_forced_phot=True,
        has_science_flux=True,
        extinction_r={"g": 3.237, "r": 2.273, "i": 1.684},
        band_wavelengths={"g": 4746.0, "r": 6366.0, "i": 7829.0},
        # 6..8, not 1..3: ZTF g is its own fastperiod channel, never pooled
        # onto LSST g. 9..15 are free for a third survey.
        band_codes={"g": 6, "r": 7, "i": 8},
        extra_params=_ztf_extra_params,
        # ZTF cutouts are 63x63 px carved out of a 3072x3080 CCD *quadrant*
        # (each 6144x6160 CCD is read out as four quadrants). An alert closer
        # than 31 px to a quadrant edge yields a clipped, off-centre cutout.
        # LEGACY-DB BEGIN (delete through LEGACY-DB END)
        legacy_prob_url_template=(
            "https://api.alerce.online/ztf/v1/objects/{oid}/probabilities"
        ),
        legacy_classifiers_url="https://api.alerce.online/ztf/v1/classifiers",
        # LEGACY-DB END
        stamp_full_size=63,
        detector_shape=(3072, 3080),
    ),
}


def SC(survey: str) -> SurveyConfig:
    try:
        return SURVEY_CONFIG[survey]
    except KeyError as e:
        raise ValueError(f"Unknown survey: {survey!r}") from e


def known_surveys() -> tuple[str, ...]:
    return tuple(SURVEY_CONFIG.keys())


#: fastperiod carries at most 16 channels (band indices 0..15).
BAND_CODE_LIMIT = 16


def band_code(survey: str, band: str) -> int | None:
    """fastperiod channel index for one (survey, band), or None if unmapped.

    None is a real answer — a band with no code simply doesn't enter a period
    search — so callers drop the channel rather than guessing an index.
    """
    return SC(survey).band_codes.get(band)


def _assert_band_codes_sane() -> None:
    """Fail at import if two surveys share a fastperiod channel index, if a
    code is outside 0..15, or if a configured band has no code.

    Loud on purpose. A reused code would silently pool two telescopes into one
    fastperiod channel and return a *plausible, wrong* period — the same class
    of failure as an unsorted array handed to np.searchsorted (trap #21), where
    the wrong answer is worse than the exception. Adding a third survey is
    exactly when this fires.
    """
    seen: dict[int, str] = {}
    for name, cfg in SURVEY_CONFIG.items():
        if not cfg.band_codes:
            continue
        for band, code in cfg.band_codes.items():
            if not isinstance(code, int) or not 0 <= code < BAND_CODE_LIMIT:
                raise ValueError(
                    f"{name}:{band} has fastperiod band code {code!r}, "
                    f"outside 0..{BAND_CODE_LIMIT - 1}"
                )
            if code in seen:
                raise ValueError(
                    f"fastperiod band code {code} is used by both "
                    f"{seen[code]} and {name}:{band} — codes must be unique "
                    "across surveys, or the two would share one channel"
                )
            seen[code] = f"{name}:{band}"
        missing = [b for b in cfg.bands if b not in cfg.band_codes]
        if missing:
            raise ValueError(
                f"{name} has bands with no fastperiod band code: {missing}"
            )


_assert_band_codes_sane()
