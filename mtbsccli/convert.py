# coding: utf-8
"""Conversion of MetaboScape data to mzTab-M and MGF formats."""

from __future__ import annotations

import math
import re
import urllib.parse
from typing import Annotated, Dict, List, Literal, Optional, Tuple

import metaPyScape
from pydantic import Field, field_serializer
from mztab_m_io.model.common import (
    CV,
    Assay,
    Database,
    MsRun,
    OptColumnMapping,
    Parameter,
    Software,
    SpectraReference,
    StudyVariable,
    StudyVariableGroup,
)
from mztab_m_io.model.mztabm import MzTabM
from mztab_m_io.model.serialization import (
    MetadataSerialization,
    SerializationContext,
    ValidationPolicy,
)
from mztab_m_io.model.section.mtd import Metadata
from mztab_m_io.model.section.sme import SmallMoleculeEvidence
from mztab_m_io.model.section.smf import SmallMoleculeFeature
from mztab_m_io.model.section.sml import SmallMoleculeSummary

# Default MetaboScape software version (matches the OpenAPI spec version).
_METABOSCAPE_VERSION = "2025b"

# URI for the MetaboScape database entry (used as a required placeholder).
_METABOSCAPE_DB_URI = "https://www.bruker.com/en/products-and-solutions/mass-spectrometry/data-analysis/metaboscape.html"

# MS CV polarity term map.
_POLARITY_PARAM: Dict[str, Parameter] = {
    "POSITIVE": Parameter(
        cv_label="MS", cv_accession="MS:1000130", name="positive scan"
    ),
    "NEGATIVE": Parameter(
        cv_label="MS", cv_accession="MS:1000129", name="negative scan"
    ),
}

_MS_CV = CV(
    id=1,
    label="MS",
    full_name="Mass Spectrometry Ontology",
    version="4.1.38",
    uri="https://raw.githubusercontent.com/HUPO-PSI/psi-ms-CV/master/psi-ms.obo",
)

_STATO_CV = CV(
    id=2,
    label="STATO",
    full_name="Statistics Ontology",
    version="2018-06-15",
    uri="https://purl.obolibrary.org/obo/stato.owl",
)

_METABOSCAPE_PARAM = Parameter(
    cv_label="MS",
    cv_accession="MS:1002342",
    name="MetaboScape",
)
_MZTAB_PROFILE = "M+S+F+E"
_NULL_DATABASE_IDENTIFIER = "mtbsc:null"
_CATEGORICAL_VARIABLE = Parameter(
    cv_label="STATO",
    cv_accession="STATO:0000252",
    name="categorical variable",
)
_MEAN_FUNCTION = Parameter(
    cv_label="MS",
    cv_accession="MS:1002962",
    name="mean",
)
_VARIATION_FUNCTION = Parameter(
    cv_label="MS",
    cv_accession="MS:1002963",
    name="variation coefficient",
)
_DUMMY_SPECTRA_REF = "index=5"
_ATOMIC_MASS: Dict[str, float] = {
    "H": 1.00782503223,
    "C": 12.0,
    "N": 14.00307400443,
    "O": 15.99491461957,
    "P": 30.97376199842,
    "S": 31.9720711744,
    "Na": 22.9897692820,
    "K": 38.9637064864,
    "Cl": 34.968852682,
    "Br": 78.9183376,
    "F": 18.99840316273,
    "I": 126.9044719,
}


class StudyVariableGroup21(StudyVariableGroup):
    study_variable_refs: Annotated[
        Optional[List[str]],
        Field(
            description="The study variables belonging to this study variable group.",
            json_schema_extra=MetadataSerialization(
                list_concatenation_str="|",
            ).model_dump(),
        ),
    ] = None


class Metadata21(Metadata):
    mztab_profile: Annotated[
        Optional[Literal["M+S+F+E"]],
        Field(
            alias="mzTab-profile",
            description="Declared mzTab-M profile.",
            json_schema_extra=MetadataSerialization(
                validation_policy=ValidationPolicy(required=True)
            ).model_dump(),
        ),
    ] = _MZTAB_PROFILE

    def to_tsv(self, context: SerializationContext) -> str:
        lines = super().to_tsv(context).splitlines()
        version_idx = next(
            (idx for idx, line in enumerate(lines) if line.startswith("MTD\tmzTab-version\t")),
            None,
        )
        profile_idx = next(
            (idx for idx, line in enumerate(lines) if line.startswith("MTD\tmzTab-profile\t")),
            None,
        )
        if (
            version_idx is not None
            and profile_idx is not None
            and profile_idx != version_idx + 1
        ):
            profile_line = lines.pop(profile_idx)
            lines.insert(version_idx + 1, profile_line)

        merged_lines: List[str] = []
        pending_key: Optional[str] = None
        pending_values: List[str] = []
        ref_pattern = re.compile(
            r"^(MTD\tstudy_variable_group\[\d+\]-study_variable_refs)\[\d+\]\t(.+)$"
        )

        def _flush_pending() -> None:
            nonlocal pending_key, pending_values
            if pending_key is not None:
                merged_lines.append(f"{pending_key}\t{'|'.join(pending_values)}")
                pending_key = None
                pending_values = []

        for line in lines:
            match = ref_pattern.match(line)
            if match:
                key, value = match.groups()
                if pending_key is not None and key != pending_key:
                    _flush_pending()
                pending_key = key
                pending_values.append(value)
                continue
            _flush_pending()
            merged_lines.append(line)
        _flush_pending()
        return "\n".join(merged_lines)


class MzTabM21(MzTabM):
    @field_serializer("metadata", mode="wrap", when_used="json")
    def serialize_metadata(self, metadata, handler):
        data = handler(metadata)
        if isinstance(metadata, Metadata21):
            data["mzTab-profile"] = metadata.mztab_profile
            for group_data, group in zip(
                data.get("study_variable_group", []), metadata.study_variable_group or []
            ):
                if isinstance(group, StudyVariableGroup21) and group.study_variable_refs:
                    refs = []
                    for ref in group.study_variable_refs:
                        match = re.fullmatch(r"study_variable\[(\d+)\]", ref)
                        if match is None:
                            raise ValueError(f"Invalid study variable reference: {ref}")
                        refs.append(int(match.group(1)))
                    group_data["study_variable_refs"] = refs
        return data

    @field_serializer("small_molecule_evidence", mode="wrap", when_used="json")
    def serialize_evidence(self, evidence, handler):
        rows = handler(evidence)
        if rows is not None:
            for row in rows:
                if "spectra_references" in row:
                    row["spectra_ref"] = row.pop("spectra_references")
                    for reference in row["spectra_ref"] or []:
                        run_id = reference.pop("ms_run_ref", None)
                        if run_id is not None:
                            reference["ms_run"] = run_id
        return rows


def _wrap(value) -> Optional[List]:
    """Return [value] if value is not None, else None."""
    return [value] if value is not None else None


def _sanitize_metabolite_name(name: Optional[str]) -> Optional[str]:
    """Replace mzTab-reserved pipe separators in metabolite names."""
    if name is None:
        return None
    return name.replace("|", " or ")


def _primary_ion(feature):
    """Return the main FeatureIon for a feature, or None."""
    if not feature.feature_ions:
        return None
    for ion in feature.feature_ions:
        if ion.main_ion:
            return ion
    return feature.feature_ions[0]


def _db_identifier(annotation) -> Optional[str]:
    """Extract the first database identifier string from an Annotation."""
    if annotation is None or not annotation.database_identifiers:
        return None
    first = annotation.database_identifiers[0]
    if isinstance(first, dict):
        return first.get("identifier")
    return getattr(first, "identifier", None)


def _msrun_location(name: str) -> str:
    """Return a valid file URI for an analysis run name."""
    return "file:///" + urllib.parse.quote(name, safe="-._~")


def _parse_charge(ion_notation: Optional[str]) -> Optional[int]:
    """Parse the integer charge from an ion notation string.

    Examples: ``'[M+H]+'`` → ``1``, ``'[M-H]-'`` → ``-1``,
    ``'[M+2H]2+'`` → ``2``.  Returns ``None`` when the notation cannot be
    parsed.
    """
    if not ion_notation:
        return None
    notation = ion_notation.strip()
    m = re.search(r"(\d*)[+-]$", notation)
    if m:
        n = int(m.group(1)) if m.group(1) else 1
        sign = 1 if notation.endswith("+") else -1
        return sign * n
    return None


def _ionmode_string(polarity: Optional[str]) -> Optional[str]:
    """Return ``'Positive'`` or ``'Negative'`` for the MGF IONMODE field."""
    if not polarity:
        return None
    p = polarity.upper()
    if p in ("POSITIVE", "POS"):
        return "Positive"
    if p in ("NEGATIVE", "NEG"):
        return "Negative"
    return None


def _find_msms_info_for_ion(msms_info_list: list, ion) -> Optional[object]:
    """Return the FeatureIonMsMsSpectrumInfo entry that matches *ion*.

    Matching is first tried by ion ID, then falls back to the first entry that
    contains at least one spectrum with signals.
    """
    if not msms_info_list:
        return None
    ion_id = getattr(ion, "id", None) if ion is not None else None
    if ion_id:
        for info in msms_info_list:
            if getattr(getattr(info, "feature_ion", None), "id", None) == ion_id:
                if info.spectra:
                    return info
    for info in msms_info_list:
        if info.spectra:
            return info
    return None


def _mean(values: List[float]) -> Optional[float]:
    """Return arithmetic mean for a non-empty list of numbers."""
    if not values:
        return None
    return sum(values) / len(values)


def _variation_coefficient(values: List[float]) -> Optional[float]:
    """Return coefficient of variation for a non-empty list of numbers."""
    if not values:
        return None
    mean_val = _mean(values)
    if mean_val in (None, 0):
        return None
    variance = sum((v - mean_val) ** 2 for v in values) / len(values)
    std_dev = variance ** 0.5
    return std_dev / mean_val


def _formula_mass(formula: Optional[str]) -> Optional[float]:
    """Return monoisotopic mass for a molecular formula."""
    if not formula:
        return None
    total = 0.0
    pos = 0
    for match in re.finditer(r"([A-Z][a-z]?)(\d*)", formula):
        if match.start() != pos:
            return None
        element, count_text = match.groups()
        mass = _ATOMIC_MASS.get(element)
        if mass is None:
            return None
        count = int(count_text) if count_text else 1
        total += mass * count
        pos = match.end()
    return total if pos == len(formula) else None


def _theoretical_mass_to_charge(
    chemical_formula: Optional[str],
    ion_notation: Optional[str],
    fallback_mass_to_charge: Optional[float] = None,
) -> Optional[float]:
    """Estimate theoretical m/z from formula and adduct notation."""
    neutral_mass = _formula_mass(chemical_formula)
    if neutral_mass is None or not ion_notation:
        return fallback_mass_to_charge

    match = re.fullmatch(r"\[(\d*)M((?:[+-][A-Za-z0-9]+)*)\](\d*)([+-])", ion_notation.strip())
    if not match:
        return fallback_mass_to_charge

    molecule_count_text, modifications, charge_count_text, _charge_sign = match.groups()
    molecule_count = int(molecule_count_text) if molecule_count_text else 1
    charge = abs(_parse_charge(ion_notation) or 0)
    if charge == 0:
        return fallback_mass_to_charge

    total_mass = neutral_mass * molecule_count
    for token_match in re.finditer(r"([+-])(\d*)([A-Za-z][A-Za-z0-9]*)", modifications):
        sign, token_count_text, token_formula = token_match.groups()
        token_mass = _formula_mass(token_formula)
        if token_mass is None:
            return fallback_mass_to_charge
        token_count = int(token_count_text) if token_count_text else 1
        total_mass += token_mass * token_count if sign == "+" else -token_mass * token_count

    charge_count = int(charge_count_text) if charge_count_text else charge
    if charge_count == 0:
        return fallback_mass_to_charge
    return total_mass / charge_count


def _iter_sample_attributes(sample) -> List[Tuple[str, str]]:
    """Return non-empty (name, value) sample attributes in their original order."""
    attrs: List[Tuple[str, str]] = []
    for attr in getattr(sample, "attributes", None) or []:
        name = getattr(attr, "name", None)
        value = getattr(attr, "value", None)
        if name and value:
            attrs.append((name, str(value)))
    return attrs


def _attribute_metadata(project_info) -> Tuple[List[str], Dict[str, List[str]]]:
    """Return declared factor order and option order from ProjectInfo.attribute."""
    factor_names: List[str] = []
    factor_value_order: Dict[str, List[str]] = {}
    for attr_type in getattr(project_info, "attribute", None) or []:
        name = getattr(attr_type, "name", None)
        if not name:
            continue
        factor_names.append(name)
        factor_value_order[name] = [
            option.name
            for option in (getattr(attr_type, "detailed_attribute_options", None) or [])
            if getattr(option, "name", None)
        ]
    return factor_names, factor_value_order


def _build_study_variables(
    analysis_ids: List[str],
    analysis_to_sample: Dict[str, metaPyScape.Sample],
    project_info: metaPyScape.ProjectInfo,
) -> Tuple[List[StudyVariableGroup21], List[StudyVariable]]:
    """Build mzTab-M 2.1 study_variable_group and study_variable metadata."""
    num_assays = len(analysis_ids) or 1

    def _undefined_design() -> Tuple[List[StudyVariableGroup21], List[StudyVariable]]:
        return (
            [
                StudyVariableGroup21(
                    id=1,
                    name=Parameter(name="undefined"),
                    description="undefined",
                    type=_CATEGORICAL_VARIABLE,
                    datatype="xsd:string",
                    study_variable_refs=["study_variable[1]"],
                )
            ],
            [
                StudyVariable(
                    id=1,
                    name="undefined",
                    description="undefined",
                    assay_refs=list(range(1, num_assays + 1)),
                    average_function=_MEAN_FUNCTION,
                    variation_function=_VARIATION_FUNCTION,
                )
            ],
        )

    factor_names, factor_value_order = _attribute_metadata(project_info)
    factor_to_values: Dict[str, Dict[str, List[int]]] = {}

    for assay_idx, aid in enumerate(analysis_ids, start=1):
        parent_sample = analysis_to_sample.get(aid)
        for factor_name, factor_value in _iter_sample_attributes(parent_sample):
            if factor_name not in factor_to_values:
                factor_to_values[factor_name] = {}
            if factor_name not in factor_names:
                factor_names.append(factor_name)
            if factor_value not in factor_value_order.setdefault(factor_name, []):
                factor_value_order[factor_name].append(factor_value)
            factor_to_values[factor_name].setdefault(factor_value, []).append(assay_idx)

    if not factor_to_values:
        return _undefined_design()

    study_variable_groups: List[StudyVariableGroup21] = []
    study_variables: List[StudyVariable] = []
    study_variable_id = 1
    group_id = 1

    for factor_name in factor_names:
        value_to_assay_ids = factor_to_values.get(factor_name)
        if not value_to_assay_ids:
            continue

        member_ids: List[int] = []
        ordered_values = factor_value_order.get(factor_name) or list(value_to_assay_ids.keys())
        for factor_value in ordered_values:
            assay_refs = value_to_assay_ids.get(factor_value)
            if not assay_refs:
                continue
            member_ids.append(study_variable_id)
            study_variables.append(
                StudyVariable(
                    id=study_variable_id,
                    name=factor_value,
                    description=factor_value,
                    assay_refs=assay_refs,
                    average_function=_MEAN_FUNCTION,
                    variation_function=_VARIATION_FUNCTION,
                )
            )
            study_variable_id += 1

        study_variable_groups.append(
            StudyVariableGroup21(
                id=group_id,
                name=Parameter(name=factor_name),
                description=factor_name,
                type=_CATEGORICAL_VARIABLE,
                datatype="xsd:string",
                study_variable_refs=[f"study_variable[{member_id}]" for member_id in member_ids],
            )
        )
        group_id += 1

    if not study_variables:
        return _undefined_design()

    return study_variable_groups, study_variables


def build_mztabm(
    project: metaPyScape.Project,
    project_info: metaPyScape.ProjectInfo,
    feature_table: list,
    samples: list,
    intensity_matrix: metaPyScape.FeatureMatrix,
    featuretable_id: str,
    polarity: Optional[str] = None,
    software_version: str = _METABOSCAPE_VERSION,
    converter_version: Optional[str] = None,
) -> MzTabM:
    """Build an :class:`MzTabM` object from MetaboScape API responses.

    Parameters
    ----------
    project:
        Project object from ``ProjectsApi.retrieve_project()``.
    project_info:
        ProjectInfo object from ``ProjectsApi.retrieve_project_info()``.
    feature_table:
        List of Feature objects from ``FeaturetableApi.retrieve_feature_table()``.
    samples:
        List of Sample objects from ``SamplesApi.list_all_samples()``.
    intensity_matrix:
        FeatureMatrix from ``FeaturetableApi.retrieve_intensity_matrix()``.
    featuretable_id:
        UUID of the feature table (used as ``mztab_id``).
    polarity:
        Scan polarity of the feature table: ``"POSITIVE"``, ``"NEGATIVE"``,
        or ``None``.  When provided, each ms_run gains a ``scan_polarity``
        entry using the appropriate MS CV term.
    software_version:
        Version string of the MetaboScape software, defaults to the value
        from the OpenAPI specification (``_METABOSCAPE_VERSION``).
    converter_version:
        Version string of the mtbsccli converter.  When provided, a second
        ``Software`` entry (``software[2]``) is added to the mzTab-M metadata
        to record the tool that performed the conversion.

    Returns
    -------
    MzTabM
        Populated mzTab-M object ready to be written with
        ``mztab_m_io.write()``.
    """
    analysis_ids: List[str] = intensity_matrix.analysis_ids or []
    ft_analysis_id_set = set(analysis_ids)

    # Build analysis-id → MetaboScape Sample lookup and collect samples that
    # have at least one analysis present in the feature table.
    analysis_to_sample: Dict[str, metaPyScape.Sample] = {}
    ft_samples_ordered: Dict[str, metaPyScape.Sample] = {}  # preserves insertion order (py3.7+)
    for sample in (samples or []):
        for analysis in (sample.analysis or []):
            if analysis.id and analysis.id in ft_analysis_id_set:
                analysis_to_sample[analysis.id] = sample
                if sample.id and sample.id not in ft_samples_ordered:
                    ft_samples_ordered[sample.id] = sample

    # Build analysis-id → display name lookup from sample metadata.
    analysis_name: Dict[str, str] = {}
    for sample in (samples or []):
        for analysis in (sample.analysis or []):
            if analysis.id:
                analysis_name[analysis.id] = analysis.name or analysis.id

    # Scan polarity parameter (may be None when polarity is unknown).
    polarity_param = _POLARITY_PARAM.get((polarity or "").upper())
    scan_polarity = [polarity_param] if polarity_param is not None else None

    # One ms_run / assay per analysis present in the feature table.
    ms_runs: List[MsRun] = []
    assays: List[Assay] = []
    for idx, aid in enumerate(analysis_ids, start=1):
        name = analysis_name.get(aid, aid)
        ms_runs.append(
            MsRun(
                id=idx,
                location=_msrun_location(name),
                scan_polarity=scan_polarity,
            )
        )
        assays.append(Assay(id=idx, name=name, ms_run_ref=[idx]))

    num_assays = len(assays) or 1
    study_variable_groups, study_variables = _build_study_variables(
        analysis_ids=analysis_ids,
        analysis_to_sample=analysis_to_sample,
        project_info=project_info,
    )

    title = getattr(project, "name", None) or featuretable_id
    description = (
        getattr(project_info, "description", None)
        or getattr(project_info, "name", None)
        or title
    )

    # Build the software list: MetaboScape as [1], mtbsccli as [2] when available.
    software_list = [
        Software(
            id=1,
            parameter=Parameter(
                cv_label=_METABOSCAPE_PARAM.cv_label,
                cv_accession=_METABOSCAPE_PARAM.cv_accession,
                name=_METABOSCAPE_PARAM.name,
                value=software_version,
            ),
        )
    ]
    if converter_version is not None:
        software_list.append(
            Software(
                id=2,
                parameter=Parameter(
                    cv_label="MS",
                    cv_accession="MS:1000799",
                    name="mtbsccli",
                    value=converter_version,
                ),
            )
        )

    MTD = Metadata21(
        mztab_version="2.1.0-M",
        mztab_profile=_MZTAB_PROFILE,
        mztab_id=featuretable_id,
        title=title,
        description=description,
        quantification_method=Parameter(
            cv_label="MS",
            cv_accession="MS:1001834",
            name="LC-MS label-free quantitation analysis",
        ),
        software=software_list,
        ms_run=ms_runs,
        assay=assays,
        study_variable_group=study_variable_groups,
        study_variable=study_variables,
        cv=[_MS_CV, _STATO_CV],
        small_molecule_quantification_unit=Parameter(
            cv_label="MS",
            cv_accession="MS:1002887",
            name="Progenesis QI normalised abundance",
        ),
        small_molecule_feature_quantification_unit=Parameter(
            cv_label="MS",
            cv_accession="MS:1002887",
            name="Progenesis QI normalised abundance",
        ),
        small_molecule_identification_reliability=Parameter(
            cv_label="MS",
            cv_accession="MS:1002896",
            name="compound identification confidence level",
        ),
        database=[
            Database(
                id=1,
                param=Parameter(
                    name=_METABOSCAPE_PARAM.name,
                    value=software_version,
                ),
                prefix="mtbsc",
                version=software_version,
                uri=_METABOSCAPE_DB_URI,
            )
        ],
        id_confidence_measure=[
            Parameter(
                cv_label="MS",
                cv_accession="MS:1002890",
                name="fragmentation score",
            )
        ],
    )

    # Build feature-id → intensity-row-index lookup.
    matrix_feature_ids: List[str] = intensity_matrix.feature_ids or []
    intensities = intensity_matrix.intensities or []
    feature_id_to_row: Dict[str, int] = {
        fid: idx for idx, fid in enumerate(matrix_feature_ids)
    }

    sml_list: List[SmallMoleculeSummary] = []
    smf_list: List[SmallMoleculeFeature] = []
    sme_list: List[SmallMoleculeEvidence] = []
    include_opt_ccs = any(
        getattr(_primary_ion(feature), "ccs", None) is not None
        for feature in (feature_table or [])
    )

    for sml_idx, feature in enumerate(feature_table or [], start=1):
        ann = feature.primary_annotation
        ion = _primary_ion(feature)
        row_idx = feature_id_to_row.get(feature.id)
        row_feature_id = (
            matrix_feature_ids[row_idx]
            if row_idx is not None and row_idx < len(matrix_feature_ids)
            else None
        )
        resolved_feature_id = row_feature_id or feature.id or f"feature_{sml_idx}"

        # Intensity row for this feature (None-padded if missing).
        if row_idx is not None and row_idx < len(intensities):
            abundance: Optional[List] = list(intensities[row_idx])
        else:
            abundance = [None] * num_assays

        # Chemical annotation fields.
        chemical_formula = ann.formula if ann else None
        chemical_name = _sanitize_metabolite_name(ann.name if ann else None)
        smiles = ann.structure_smiles if ann else None
        inchi = ann.structure_inchi if ann else None

        # Ensure theoretical_neutral_mass is null when chemical_formula is null.
        theoretical_neutral_mass = feature.mass if chemical_formula else None

        # database_identifier: use real ID if available; fall back to a dummy
        # mtbsc-prefixed placeholder when formula is known but no DB ID.
        raw_db_id = _db_identifier(ann)
        if chemical_formula and raw_db_id is None:
            db_identifier: Optional[str] = f"mtbsc:unknown_{sml_idx}"
        else:
            db_identifier = raw_db_id

        # reliability: "3" (putatively characterized) when the exact mass is
        # known (i.e. a chemical formula is available), "4" (unknown) otherwise.
        reliability = "3" if chemical_formula else "4"
        abundance_by_sv: List[Optional[float]] = []
        variation_by_sv: List[Optional[float]] = []
        for sv in study_variables:
            sv_values: List[float] = []
            for assay_ref in sv.assay_refs or []:
                assay_idx = assay_ref - 1
                if assay_idx < 0 or assay_idx >= len(abundance):
                    continue
                assay_value = abundance[assay_idx]
                if assay_value is None:
                    continue
                sv_values.append(assay_value)
            abundance_by_sv.append(_mean(sv_values))
            variation_by_sv.append(_variation_coefficient(sv_values))

        sml = SmallMoleculeSummary(
            sml_id=sml_idx,
            smf_id_refs=[sml_idx],
            database_identifier=_wrap(db_identifier),
            chemical_formula=_wrap(chemical_formula),
            smiles=_wrap(smiles),
            inchi=_wrap(inchi),
            chemical_name=_wrap(chemical_name),
            theoretical_neutral_mass=_wrap(theoretical_neutral_mass),
            adduct_ions=_wrap(ion.ion_notation if ion else None),
            reliability=reliability,
            abundance_assay=abundance,
            abundance_study_variable=abundance_by_sv,
            abundance_variation_study_variable=variation_by_sv,
        )
        sml_list.append(sml)

        smf_opt = [OptColumnMapping(identifier="global_featureId", value=resolved_feature_id)]
        if include_opt_ccs:
            smf_opt.append(
                OptColumnMapping(
                    identifier="global_CCS",
                    value=None if ion is None or ion.ccs is None else str(ion.ccs),
                )
            )

        smf = SmallMoleculeFeature(
            smf_id=sml_idx,
            sml_id_refs=[sml_idx],
            sme_id_refs=[sml_idx],
            adduct_ion=ion.ion_notation if ion else None,
            exp_mass_to_charge=ion.mz if ion else None,
            charge=abs(_parse_charge(ion.ion_notation if ion else None) or 1),
            retention_time_in_seconds=feature.rt_in_seconds,
            abundance_assay=abundance,
            opt=smf_opt,
        )
        smf_list.append(smf)

        aq_scores = getattr(ann, "aq_scores", None) if ann else None
        msms_score = getattr(aq_scores, "msms_score", None)
        if msms_score is not None and not math.isfinite(msms_score):
            msms_score = None
        uses_msms = bool(
            ann
            and (
                getattr(aq_scores, "msms_score", None) is not None
                or getattr(aq_scores, "msms_aq_score", None) is not None
                or getattr(ann, "annotated_ms_ms_fragment_details", None)
            )
        )
        sme_list.append(
            SmallMoleculeEvidence(
                sme_id=sml_idx,
                evidence_input_id=resolved_feature_id,
                database_identifier=db_identifier or _NULL_DATABASE_IDENTIFIER,
                chemical_formula=chemical_formula,
                smiles=smiles,
                inchi=inchi,
                chemical_name=chemical_name,
                adduct_ion=ion.ion_notation if ion else None,
                exp_mass_to_charge=(ion.mz if ion and ion.mz is not None else feature.mass),
                charge=abs(_parse_charge(ion.ion_notation if ion else None) or 1),
                theoretical_mass_to_charge=_theoretical_mass_to_charge(
                    chemical_formula=chemical_formula,
                    ion_notation=ion.ion_notation if ion else None,
                    fallback_mass_to_charge=(
                        ion.mz if ion and ion.mz is not None else feature.mass
                    ),
                ),
                spectra_references=[
                    SpectraReference(ms_run=1, reference=_DUMMY_SPECTRA_REF)
                ],
                identification_method=Parameter(
                    name=_METABOSCAPE_PARAM.name,
                    value=software_version,
                ),
                ms_level=Parameter(
                    cv_label="MS",
                    cv_accession="MS:1000511",
                    name="ms level",
                    value="2" if uses_msms else "1",
                ),
                id_confidence_measure=[msms_score],
                rank=1,
                opt=[OptColumnMapping(identifier="global_featureId", value=resolved_feature_id)],
            )
        )

    return MzTabM21(
        metadata=MTD,
        small_molecule_summary=sml_list,
        small_molecule_feature=smf_list,
        small_molecule_evidence=sme_list,
    )


def build_mgf(
    feature_table: list,
    msms_map: Dict[str, list],
    ms1_map: Dict[str, list],
    polarity: Optional[str] = None,
) -> str:
    """Build an MGF string suitable for GNPS submission.

    One ``BEGIN IONS``/``END IONS`` block is written per feature that has at
    least one MS/MS spectrum with peaks.  Features without MS/MS data are
    silently skipped.

    Parameters
    ----------
    feature_table:
        List of Feature objects from ``FeaturetableApi.retrieve_feature_table()``.
    msms_map:
        Mapping from feature ID to the list of
        ``FeatureIonMsMsSpectrumInfo`` objects returned by
        ``FeaturetableApi.retrieve_feature_ms_ms_spectra()``.
    ms1_map:
        Mapping from feature ID to the list of
        ``FeatureIonMsSpectrumInfo`` objects returned by
        ``FeaturetableApi.retrieve_feature_ion_ms_spectra()``.
        Used to look up the precursor intensity for the ``PEPMASS`` line.
    polarity:
        Scan polarity from the ``FeatureTable`` metadata attribute:
        ``"POSITIVE"``, ``"NEGATIVE"``, or ``None``.  When provided, the
        ``IONMODE`` field is included in each spectrum block.

    Returns
    -------
    str
        MGF-formatted text ready to be written to a ``.mgf`` file.

    Notes
    -----
    The following fields in the produced MGF are non-standard extensions and
    may not be recognised by all tools, but carry useful MetaboScape metadata:

    ``ADDUCT``
        Ion notation (e.g. ``[M+H]+``).
    ``CCS``
        Ion mobility collision cross-section in Å².
    ``FEATURE_ID``
        MetaboScape internal feature UUID.
    ``FORMULA``
        Molecular formula from the primary annotation.
    ``IONMODE``
        Scan polarity (``Positive`` or ``Negative``).
    ``MSLEVEL``
        Fixed value ``2``.
    """
    ion_mode = _ionmode_string(polarity)
    lines: List[str] = []

    for feat_idx, feature in enumerate(feature_table or [], start=1):
        ann = feature.primary_annotation

        msms_info_list = msms_map.get(feature.id) or []
        ion = _primary_ion(feature)
        msms_info = _find_msms_info_for_ion(msms_info_list, ion)

        if not msms_info or not msms_info.spectra:
            continue

        spectrum = msms_info.spectra[0]
        if not spectrum.signals:
            continue

        # Prefer the ion stored inside FeatureIonMsMsSpectrumInfo as it may
        # carry more complete information than the feature's own ion list.
        active_ion = getattr(msms_info, "feature_ion", None) or ion

        lines.append("BEGIN IONS")

        # TITLE: use compound name when available, otherwise Feature_N where N
        # is the overall feature index (counting all features, including annotated ones).
        compound_name = getattr(ann, "name", None) if ann else None
        title = compound_name if compound_name else f"Feature_{feat_idx}"
        lines.append(f"TITLE={title}")

        lines.append(f"SCANS={feat_idx}")
        lines.append("MSLEVEL=2")

        if ion_mode:
            lines.append(f"IONMODE={ion_mode}")

        precursor_mz = getattr(active_ion, "mz", None) if active_ion else None
        if precursor_mz is None:
            precursor_mz = feature.mass

        # Look up precursor intensity from the MS1 isotope cluster.
        precursor_intensity: Optional[float] = None
        active_ion_id = getattr(active_ion, "id", None) if active_ion else None
        for ms1_info in (ms1_map.get(feature.id) or []):
            ms1_ion = getattr(ms1_info, "feature_ion", None)
            ms1_ion_id = getattr(ms1_ion, "id", None) if ms1_ion else None
            if active_ion_id and ms1_ion_id and ms1_ion_id != active_ion_id:
                continue
            for ms1_sp in ms1_info.spectra or []:
                signals = ms1_sp.signals or []
                if signals:
                    precursor_intensity = max(
                        (s.intensity for s in signals if s.intensity is not None),
                        default=None,
                    )
                    break
            if precursor_intensity is not None:
                break

        charge = (
            _parse_charge(getattr(active_ion, "ion_notation", None))
            if active_ion
            else None
        )

        if precursor_mz is not None:
            pepmass_parts = [str(precursor_mz)]
            if precursor_intensity is not None:
                pepmass_parts.append(str(precursor_intensity))
                if charge is not None:
                    pepmass_parts.append(str(charge))
            lines.append(f"PEPMASS={' '.join(pepmass_parts)}")

        if charge is not None:
            sign = "+" if charge >= 0 else "-"
            lines.append(f"CHARGE={abs(charge)}{sign}")

        if feature.rt_in_seconds is not None:
            lines.append(f"RTINSECONDS={feature.rt_in_seconds}")

        ion_notation = getattr(active_ion, "ion_notation", None) if active_ion else None
        if ion_notation:
            lines.append(f"ADDUCT={ion_notation}")

        ccs = getattr(active_ion, "ccs", None) if active_ion else None
        if ccs is not None:
            lines.append(f"CCS={ccs}")

        if ann and getattr(ann, "formula", None):
            lines.append(f"FORMULA={ann.formula}")

        if feature.id:
            lines.append(f"FEATURE_ID={feature.id}")

        for signal in spectrum.signals:
            lines.append(f"{signal.mz}\t{signal.intensity}")

        lines.append("END IONS")
        lines.append("")

    return "\n".join(lines)
