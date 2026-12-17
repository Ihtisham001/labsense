"""Deterministic seed registry for LabSense canonical tests, aliases, units, and conversions.

Safety guarantees:
- Never invents clinically authoritative reference ranges (reference_low/high remain NULL).
- Never coerces qualitative analytes to numeric conversions.
- Binds every unit conversion factor explicitly to a canonical analyte and documented formula.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    Integer,
    Numeric,
    String,
    Text,
    Uuid,
    column,
    func,
    inspect,
    select,
    table,
)
from sqlalchemy.orm import Session

from app.models.lab_report import TestParameter
from app.models.test_catalogue import LabUnit, TestParameterAlias, UnitConversionRule


def normalize_test_label(raw: str) -> str:
    """Normalize whitespace, punctuation, and casing cleanly without modifying stored text."""
    cleaned = raw.strip().lower()
    cleaned = cleaned.replace("(", " ").replace(")", " ")
    cleaned = re.sub(r"[+\-_/,:;]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


UNIT_DISPLAY_CANONICAL_MAP: dict[str, str] = {
    "mg/dl": "mg/dL",
    "mmol/l": "mmol/L",
    "umol/l": "µmol/L",
    "µmol/l": "µmol/L",
    "g/dl": "g/dL",
    "g/l": "g/L",
    "u/l": "U/L",
    "iu/l": "IU/L",
    "cells/ul": "cells/µL",
    "cells/µl": "cells/µL",
    "cells/cumm": "cells/cumm",
    "/cumm": "/cumm",
    "10^3/ul": "10^3/µL",
    "10^3/µl": "10^3/µL",
    "10^6/ul": "10^6/µL",
    "10^6/µl": "10^6/µL",
    "ml/min/1.73m2": "mL/min/1.73m²",
    "ml/min/1.73m²": "mL/min/1.73m²",
    "ml/min/1.73 m2": "mL/min/1.73m²",
    "ml/min/1.73 m²": "mL/min/1.73m²",
    "%": "%",
    "meq/l": "mEq/L",
    "mg/l": "mg/L",
    "miu/l": "mIU/L",
    "uiu/ml": "uIU/mL",
    "µiu/ml": "uIU/mL",
    "ng/dl": "ng/dL",
    "pg/ml": "pg/mL",
    "ng/ml": "ng/mL",
    "pmol/l": "pmol/L",
    "fl": "fL",
    "pg": "pg",
    "mm/hr": "mm/hr",
    "ph": "pH",
    "ratio": "ratio",
    "qualitative": "qualitative",
}


def normalize_unit_symbol(raw: str | None) -> str | None:
    """Canonicalize harmless unit casing/micro-symbol variations for matching rules."""
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    collapsed = re.sub(r"\s+", " ", stripped)
    return UNIT_DISPLAY_CANONICAL_MAP.get(collapsed.lower(), collapsed)


@dataclass(frozen=True)
class UnitSpec:
    code: str
    display_name: str
    dimension: str


@dataclass(frozen=True)
class AliasSpec:
    alias_name: str
    is_ambiguous: bool = False
    priority: int = 100
    notes: str | None = None


@dataclass(frozen=True)
class ConversionSpec:
    from_unit: str
    to_unit: str
    multiplier: Decimal
    formula_description: str
    scientific_basis: str
    offset_value: Decimal = Decimal("0")


@dataclass(frozen=True)
class CanonicalTestSpec:
    code: str
    name: str
    category: str
    category_slug: str
    standard_unit: str
    value_type: str
    loinc_code: str | None
    description: str
    aliases: tuple[AliasSpec, ...]
    conversions: tuple[ConversionSpec, ...] = ()


CANONICAL_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("cbc", "Complete Blood Count (CBC)"),
    ("blood_glucose", "Blood Glucose"),
    ("lipid_profile", "Lipid Profile"),
    ("liver_function", "Liver Function"),
    ("kidney_function", "Kidney Function"),
    ("thyroid_function", "Thyroid Function"),
    ("urine_analysis", "Urine Analysis"),
    ("electrolytes", "Electrolytes"),
    ("inflammatory_markers", "Inflammatory Markers"),
)


SEED_UNITS: tuple[UnitSpec, ...] = (
    UnitSpec("mg/dL", "Milligrams per deciliter", "mass_concentration"),
    UnitSpec("mmol/L", "Millimoles per liter", "molar_concentration"),
    UnitSpec("µmol/L", "Micromoles per liter", "molar_concentration"),
    UnitSpec("g/dL", "Grams per deciliter", "mass_concentration"),
    UnitSpec("g/L", "Grams per liter", "mass_concentration"),
    UnitSpec("mg/L", "Milligrams per liter", "mass_concentration"),
    UnitSpec("U/L", "Units per liter", "catalytic_activity"),
    UnitSpec("IU/L", "International units per liter", "catalytic_activity"),
    UnitSpec("cells/µL", "Cells per microliter", "cell_count"),
    UnitSpec("cells/cumm", "Cells per cubic millimeter", "cell_count"),
    UnitSpec("/cumm", "Per cubic millimeter", "cell_count"),
    UnitSpec("10^3/µL", "Thousand cells per microliter", "cell_count"),
    UnitSpec("10^6/µL", "Million cells per microliter", "cell_count"),
    UnitSpec("mL/min/1.73m²", "Milliliters per minute per 1.73 m² BSA", "filtration_rate"),
    UnitSpec("%", "Percent", "percentage"),
    UnitSpec("mEq/L", "Milliequivalents per liter", "equivalent_concentration"),
    UnitSpec("mIU/L", "Milli-international units per liter", "hormone_activity"),
    UnitSpec("uIU/mL", "Micro-international units per milliliter", "hormone_activity"),
    UnitSpec("ng/dL", "Nanograms per deciliter", "mass_concentration"),
    UnitSpec("pg/mL", "Picograms per milliliter", "mass_concentration"),
    UnitSpec("pmol/L", "Picomoles per liter", "molar_concentration"),
    UnitSpec("fL", "Femtoliters", "volume"),
    UnitSpec("pg", "Picograms", "mass"),
    UnitSpec("mm/hr", "Millimeters per hour", "rate"),
    UnitSpec("pH", "pH units", "dimensionless"),
    UnitSpec("ratio", "Dimensionless ratio", "dimensionless"),
    UnitSpec("qualitative", "Qualitative observation", "qualitative"),
)


SEED_CANONICAL_TESTS: tuple[CanonicalTestSpec, ...] = (
    # 1. Complete Blood Count (CBC)
    CanonicalTestSpec(
        code="HGB",
        name="Hemoglobin",
        category="Complete Blood Count (CBC)",
        category_slug="cbc",
        standard_unit="g/dL",
        value_type="numeric",
        loinc_code="718-7",
        description="Oxygen-carrying metalloprotein in red blood cells.",
        aliases=(
            AliasSpec("Hb"),
            AliasSpec("Hgb"),
            AliasSpec("Haemoglobin"),
            AliasSpec("Hemoglobin (Hb)"),
        ),
        conversions=(
            ConversionSpec(
                "g/L",
                "g/dL",
                Decimal("0.10000000"),
                "Divide g/L by 10 (× 0.1) to obtain g/dL",
                "Exact SI volume conversion (1 L = 10 dL)",
            ),
            ConversionSpec(
                "g/dL",
                "g/L",
                Decimal("10.00000000"),
                "Multiply g/dL by 10 to obtain g/L",
                "Exact SI volume conversion (1 dL = 0.1 L)",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="RBC",
        name="RBC Count",
        category="Complete Blood Count (CBC)",
        category_slug="cbc",
        standard_unit="10^6/µL",
        value_type="numeric",
        loinc_code="789-8",
        description="Erythrocyte concentration in whole blood.",
        aliases=(
            AliasSpec("RBC"),
            AliasSpec("Red Blood Cell Count"),
            AliasSpec("Erythrocyte Count"),
            AliasSpec("Total RBC"),
        ),
    ),
    CanonicalTestSpec(
        code="WBC",
        name="Total WBC Count",
        category="Complete Blood Count (CBC)",
        category_slug="cbc",
        standard_unit="cells/µL",
        value_type="numeric",
        loinc_code="6690-2",
        description="Total leukocyte count per microliter of blood.",
        aliases=(
            AliasSpec("TLC"),
            AliasSpec("WBC Count"),
            AliasSpec("WBC"),
            AliasSpec("Total Leukocyte Count"),
            AliasSpec("Leukocyte Count"),
            AliasSpec("White Blood Cell Count"),
        ),
        conversions=(
            ConversionSpec(
                "10^3/µL",
                "cells/µL",
                Decimal("1000.00000000"),
                "Multiply 10^3/µL by 1,000 to obtain cells/µL",
                "SI prefix definition (10^3 = 1,000)",
            ),
            ConversionSpec(
                "cells/µL",
                "10^3/µL",
                Decimal("0.00100000"),
                "Divide cells/µL by 1,000 to obtain 10^3/µL",
                "SI prefix definition (10^-3 = 0.001)",
            ),
            ConversionSpec(
                "cells/cumm",
                "cells/µL",
                Decimal("1.00000000"),
                "1 cells/cumm equals 1 cells/µL",
                "1 mm³ (cumm) equals 1 µL exactly",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="PLT",
        name="Platelet Count",
        category="Complete Blood Count (CBC)",
        category_slug="cbc",
        standard_unit="10^3/µL",
        value_type="numeric",
        loinc_code="777-3",
        description="Thrombocyte concentration in whole blood.",
        aliases=(
            AliasSpec("Platelets"),
            AliasSpec("PLT"),
            AliasSpec("Thrombocyte Count"),
            AliasSpec("Platelet"),
        ),
        conversions=(
            ConversionSpec(
                "cells/µL",
                "10^3/µL",
                Decimal("0.00100000"),
                "Divide cells/µL by 1,000 to obtain 10^3/µL",
                "SI prefix scaling (10^3/µL)",
            ),
            ConversionSpec(
                "/cumm",
                "10^3/µL",
                Decimal("0.00100000"),
                "Divide /cumm by 1,000 to obtain 10^3/µL",
                "1 mm³ = 1 µL; scaled by 10^-3",
            ),
            ConversionSpec(
                "cells/cumm",
                "10^3/µL",
                Decimal("0.00100000"),
                "Divide cells/cumm by 1,000 to obtain 10^3/µL",
                "1 mm³ = 1 µL; scaled by 10^-3",
            ),
            ConversionSpec(
                "10^3/µL",
                "cells/µL",
                Decimal("1000.00000000"),
                "Multiply 10^3/µL by 1,000 to obtain cells/µL",
                "SI prefix scaling",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="HCT",
        name="Hematocrit",
        category="Complete Blood Count (CBC)",
        category_slug="cbc",
        standard_unit="%",
        value_type="numeric",
        loinc_code="4544-3",
        description="Packed red blood cell volume percentage.",
        aliases=(
            AliasSpec("PCV"),
            AliasSpec("Packed Cell Volume"),
            AliasSpec("HCT"),
            AliasSpec("Haematocrit"),
        ),
    ),
    CanonicalTestSpec(
        code="MCV",
        name="Mean Corpuscular Volume",
        category="Complete Blood Count (CBC)",
        category_slug="cbc",
        standard_unit="fL",
        value_type="numeric",
        loinc_code="787-2",
        description="Average red blood cell volume.",
        aliases=(
            AliasSpec("MCV"),
            AliasSpec("Mean Corpuscular Volume (MCV)"),
        ),
    ),
    # 2. Blood Glucose
    CanonicalTestSpec(
        code="GLU_FASTING",
        name="Fasting Glucose",
        category="Blood Glucose",
        category_slug="blood_glucose",
        standard_unit="mg/dL",
        value_type="numeric",
        loinc_code="1558-6",
        description="Fasting plasma or serum glucose measurement.",
        aliases=(
            AliasSpec("FBS"),
            AliasSpec("Fasting Blood Sugar"),
            AliasSpec("Fasting Plasma Glucose"),
            AliasSpec("FPG"),
            AliasSpec("Glucose Fasting"),
            AliasSpec(
                "Blood Sugar",
                is_ambiguous=True,
                notes="Unspecified fasting vs. random state",
            ),
            AliasSpec("Glucose", is_ambiguous=True, notes="Unspecified fasting vs. postprandial"),
        ),
        conversions=(
            ConversionSpec(
                "mmol/L",
                "mg/dL",
                Decimal("18.01560000"),
                "Multiply mmol/L by 18.0156 to obtain mg/dL",
                "D-glucose molar mass 180.156 g/mol",
            ),
            ConversionSpec(
                "mg/dL",
                "mmol/L",
                Decimal("0.05550750"),
                "Multiply mg/dL by 0.0555075 to obtain mmol/L",
                "D-glucose molar mass 180.156 g/mol",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="HBA1C",
        name="HbA1c",
        category="Blood Glucose",
        category_slug="blood_glucose",
        standard_unit="%",
        value_type="numeric",
        loinc_code="4548-4",
        description="Glycated hemoglobin percentage (NGSP).",
        aliases=(
            AliasSpec("Glycated Hemoglobin"),
            AliasSpec("Hemoglobin A1c"),
            AliasSpec("A1c"),
        ),
    ),
    CanonicalTestSpec(
        code="GLU_PP",
        name="Postprandial Glucose",
        category="Blood Glucose",
        category_slug="blood_glucose",
        standard_unit="mg/dL",
        value_type="numeric",
        loinc_code="1521-4",
        description="Post-meal blood glucose measurement.",
        aliases=(
            AliasSpec("PPBS"),
            AliasSpec("Post Prandial Blood Sugar"),
            AliasSpec("2-Hour Postprandial Glucose"),
            AliasSpec("Glucose", is_ambiguous=True, notes="Unspecified glucose timing"),
        ),
        conversions=(
            ConversionSpec(
                "mmol/L",
                "mg/dL",
                Decimal("18.01560000"),
                "Multiply mmol/L by 18.0156 to obtain mg/dL",
                "D-glucose molar mass 180.156 g/mol",
            ),
            ConversionSpec(
                "mg/dL",
                "mmol/L",
                Decimal("0.05550750"),
                "Multiply mg/dL by 0.0555075 to obtain mmol/L",
                "D-glucose molar mass 180.156 g/mol",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="GLU_RANDOM",
        name="Random Glucose",
        category="Blood Glucose",
        category_slug="blood_glucose",
        standard_unit="mg/dL",
        value_type="numeric",
        loinc_code="2345-7",
        description="Non-fasting random blood glucose concentration.",
        aliases=(
            AliasSpec("RBS"),
            AliasSpec("Random Blood Sugar"),
            AliasSpec(
                "Blood Sugar",
                is_ambiguous=True,
                notes="Unspecified fasting vs. random state",
            ),
        ),
        conversions=(
            ConversionSpec(
                "mmol/L",
                "mg/dL",
                Decimal("18.01560000"),
                "Multiply mmol/L by 18.0156 to obtain mg/dL",
                "D-glucose molar mass 180.156 g/mol",
            ),
            ConversionSpec(
                "mg/dL",
                "mmol/L",
                Decimal("0.05550750"),
                "Multiply mg/dL by 0.0555075 to obtain mmol/L",
                "D-glucose molar mass 180.156 g/mol",
            ),
        ),
    ),
    # 3. Lipid Profile
    CanonicalTestSpec(
        code="CHOL_TOTAL",
        name="Total Cholesterol",
        category="Lipid Profile",
        category_slug="lipid_profile",
        standard_unit="mg/dL",
        value_type="numeric",
        loinc_code="2093-3",
        description="Total serum cholesterol.",
        aliases=(
            AliasSpec("Serum Cholesterol"),
            AliasSpec("Cholesterol Total"),
            AliasSpec("TC"),
            AliasSpec(
                "Cholesterol",
                is_ambiguous=True,
                notes="Unspecified total vs. HDL/LDL fraction",
            ),
        ),
        conversions=(
            ConversionSpec(
                "mmol/L",
                "mg/dL",
                Decimal("38.66980000"),
                "Multiply mmol/L by 38.6698 to obtain mg/dL",
                "Cholesterol molar mass 386.65 g/mol",
            ),
            ConversionSpec(
                "mg/dL",
                "mmol/L",
                Decimal("0.02586000"),
                "Multiply mg/dL by 0.02586 to obtain mmol/L",
                "Cholesterol molar mass 386.65 g/mol",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="HDL",
        name="HDL Cholesterol",
        category="Lipid Profile",
        category_slug="lipid_profile",
        standard_unit="mg/dL",
        value_type="numeric",
        loinc_code="2085-9",
        description="High-density lipoprotein cholesterol.",
        aliases=(
            AliasSpec("HDL"),
            AliasSpec("HDL-C"),
            AliasSpec("High Density Lipoprotein"),
        ),
        conversions=(
            ConversionSpec(
                "mmol/L",
                "mg/dL",
                Decimal("38.66980000"),
                "Multiply mmol/L by 38.6698 to obtain mg/dL",
                "Cholesterol molar mass 386.65 g/mol",
            ),
            ConversionSpec(
                "mg/dL",
                "mmol/L",
                Decimal("0.02586000"),
                "Multiply mg/dL by 0.02586 to obtain mmol/L",
                "Cholesterol molar mass 386.65 g/mol",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="LDL",
        name="LDL Cholesterol",
        category="Lipid Profile",
        category_slug="lipid_profile",
        standard_unit="mg/dL",
        value_type="numeric",
        loinc_code="2089-1",
        description="Low-density lipoprotein cholesterol.",
        aliases=(
            AliasSpec("LDL"),
            AliasSpec("LDL-C"),
            AliasSpec("Low Density Lipoprotein"),
        ),
        conversions=(
            ConversionSpec(
                "mmol/L",
                "mg/dL",
                Decimal("38.66980000"),
                "Multiply mmol/L by 38.6698 to obtain mg/dL",
                "Cholesterol molar mass 386.65 g/mol",
            ),
            ConversionSpec(
                "mg/dL",
                "mmol/L",
                Decimal("0.02586000"),
                "Multiply mg/dL by 0.02586 to obtain mmol/L",
                "Cholesterol molar mass 386.65 g/mol",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="TRIG",
        name="Triglycerides",
        category="Lipid Profile",
        category_slug="lipid_profile",
        standard_unit="mg/dL",
        value_type="numeric",
        loinc_code="2571-8",
        description="Serum triglyceride concentration.",
        aliases=(
            AliasSpec("TG"),
            AliasSpec("Serum Triglycerides"),
            AliasSpec("TRIG"),
        ),
        conversions=(
            ConversionSpec(
                "mmol/L",
                "mg/dL",
                Decimal("88.57400000"),
                "Multiply mmol/L by 88.574 to obtain mg/dL",
                "Triolein mean triglyceride molar mass ~885.4 g/mol",
            ),
            ConversionSpec(
                "mg/dL",
                "mmol/L",
                Decimal("0.01129000"),
                "Multiply mg/dL by 0.01129 to obtain mmol/L",
                "Triolein mean triglyceride molar mass ~885.4 g/mol",
            ),
        ),
    ),
    # 4. Liver Function
    CanonicalTestSpec(
        code="ALT",
        name="ALT",
        category="Liver Function",
        category_slug="liver_function",
        standard_unit="U/L",
        value_type="numeric",
        loinc_code="1742-6",
        description="Alanine aminotransferase catalytic activity.",
        aliases=(
            AliasSpec("SGPT"),
            AliasSpec("ALT (SGPT)"),
            AliasSpec("Alanine Aminotransferase"),
            AliasSpec("Alanine Transaminase"),
        ),
        conversions=(
            ConversionSpec(
                "IU/L",
                "U/L",
                Decimal("1.00000000"),
                "1 IU/L equals 1 U/L for enzyme activity",
                "Equivalent catalytic unit definition",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="AST",
        name="AST",
        category="Liver Function",
        category_slug="liver_function",
        standard_unit="U/L",
        value_type="numeric",
        loinc_code="1920-8",
        description="Aspartate aminotransferase catalytic activity.",
        aliases=(
            AliasSpec("SGOT"),
            AliasSpec("AST (SGOT)"),
            AliasSpec("Aspartate Aminotransferase"),
            AliasSpec("Aspartate Transaminase"),
        ),
        conversions=(
            ConversionSpec(
                "IU/L",
                "U/L",
                Decimal("1.00000000"),
                "1 IU/L equals 1 U/L for enzyme activity",
                "Equivalent catalytic unit definition",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="BIL_TOTAL",
        name="Total Bilirubin",
        category="Liver Function",
        category_slug="liver_function",
        standard_unit="mg/dL",
        value_type="numeric",
        loinc_code="1975-2",
        description="Combined conjugated and unconjugated serum bilirubin.",
        aliases=(
            AliasSpec("Bilirubin Total"),
            AliasSpec("T-Bil"),
            AliasSpec("Serum Bilirubin Total"),
            AliasSpec(
                "Bilirubin",
                is_ambiguous=True,
                notes="Unspecified total vs. direct fraction",
            ),
        ),
        conversions=(
            ConversionSpec(
                "µmol/L",
                "mg/dL",
                Decimal("0.05848000"),
                "Multiply µmol/L by 0.05848 to obtain mg/dL",
                "Bilirubin molar mass 584.66 g/mol",
            ),
            ConversionSpec(
                "mg/dL",
                "µmol/L",
                Decimal("17.10400000"),
                "Multiply mg/dL by 17.104 to obtain µmol/L",
                "Bilirubin molar mass 584.66 g/mol",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="ALP",
        name="Alkaline Phosphatase",
        category="Liver Function",
        category_slug="liver_function",
        standard_unit="U/L",
        value_type="numeric",
        loinc_code="6768-6",
        description="Serum alkaline phosphatase enzyme activity.",
        aliases=(
            AliasSpec("ALP"),
            AliasSpec("Alk Phos"),
            AliasSpec("SAP"),
        ),
        conversions=(
            ConversionSpec(
                "IU/L",
                "U/L",
                Decimal("1.00000000"),
                "1 IU/L equals 1 U/L for enzyme activity",
                "Equivalent catalytic unit definition",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="ALB",
        name="Albumin",
        category="Liver Function",
        category_slug="liver_function",
        standard_unit="g/dL",
        value_type="numeric",
        loinc_code="1751-7",
        description="Serum albumin protein concentration.",
        aliases=(
            AliasSpec("Serum Albumin"),
            AliasSpec("ALB"),
        ),
        conversions=(
            ConversionSpec(
                "g/L",
                "g/dL",
                Decimal("0.10000000"),
                "Multiply g/L by 0.1 to obtain g/dL",
                "Exact SI volume conversion",
            ),
            ConversionSpec(
                "g/dL",
                "g/L",
                Decimal("10.00000000"),
                "Multiply g/dL by 10 to obtain g/L",
                "Exact SI volume conversion",
            ),
        ),
    ),
    # 5. Kidney Function
    CanonicalTestSpec(
        code="CREAT",
        name="Creatinine",
        category="Kidney Function",
        category_slug="kidney_function",
        standard_unit="mg/dL",
        value_type="numeric",
        loinc_code="2160-0",
        description="Serum creatinine concentration.",
        aliases=(
            AliasSpec("Serum Creatinine"),
            AliasSpec("SCr"),
            AliasSpec("Cr"),
            AliasSpec("Creatinine Serum"),
        ),
        conversions=(
            ConversionSpec(
                "µmol/L",
                "mg/dL",
                Decimal("0.01131200"),
                "Multiply µmol/L by 0.011312 to obtain mg/dL",
                "Creatinine molar mass 113.12 g/mol",
            ),
            ConversionSpec(
                "mg/dL",
                "µmol/L",
                Decimal("88.40000000"),
                "Multiply mg/dL by 88.4 to obtain µmol/L",
                "Creatinine molar mass 113.12 g/mol",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="UREA",
        name="Urea",
        category="Kidney Function",
        category_slug="kidney_function",
        standard_unit="mg/dL",
        value_type="numeric",
        loinc_code="3091-6",
        description="Whole serum urea concentration (distinct from BUN).",
        aliases=(
            AliasSpec("Serum Urea"),
            AliasSpec("Blood Urea"),
        ),
        conversions=(
            ConversionSpec(
                "mmol/L",
                "mg/dL",
                Decimal("6.00600000"),
                "Multiply Urea mmol/L by 6.006 to obtain Urea mg/dL",
                "Urea molar mass 60.06 g/mol",
            ),
            ConversionSpec(
                "mg/dL",
                "mmol/L",
                Decimal("0.16650000"),
                "Multiply Urea mg/dL by 0.1665 to obtain Urea mmol/L",
                "Urea molar mass 60.06 g/mol",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="BUN",
        name="Blood Urea Nitrogen",
        category="Kidney Function",
        category_slug="kidney_function",
        standard_unit="mg/dL",
        value_type="numeric",
        loinc_code="3094-0",
        description="Urea nitrogen mass concentration.",
        aliases=(
            AliasSpec("BUN"),
            AliasSpec("Urea Nitrogen"),
        ),
        conversions=(
            ConversionSpec(
                "mmol/L",
                "mg/dL",
                Decimal("2.80100000"),
                "Multiply BUN mmol/L by 2.801 to obtain BUN mg/dL",
                "Nitrogen content (2 N atoms = 28.01 g/mol)",
            ),
            ConversionSpec(
                "mg/dL",
                "mmol/L",
                Decimal("0.35700000"),
                "Multiply BUN mg/dL by 0.357 to obtain BUN mmol/L",
                "Nitrogen content (2 N atoms = 28.01 g/mol)",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="EGFR",
        name="eGFR",
        category="Kidney Function",
        category_slug="kidney_function",
        standard_unit="mL/min/1.73m²",
        value_type="numeric",
        loinc_code="62238-1",
        description="Estimated glomerular filtration rate.",
        aliases=(
            AliasSpec("Estimated GFR"),
            AliasSpec("GFR"),
        ),
    ),
    CanonicalTestSpec(
        code="URIC_ACID",
        name="Uric Acid",
        category="Kidney Function",
        category_slug="kidney_function",
        standard_unit="mg/dL",
        value_type="numeric",
        loinc_code="3084-1",
        description="Serum urate concentration.",
        aliases=(
            AliasSpec("Serum Uric Acid"),
            AliasSpec("Urate"),
        ),
        conversions=(
            ConversionSpec(
                "µmol/L",
                "mg/dL",
                Decimal("0.01681000"),
                "Multiply µmol/L by 0.01681 to obtain mg/dL",
                "Uric acid molar mass 168.11 g/mol",
            ),
            ConversionSpec(
                "mg/dL",
                "µmol/L",
                Decimal("59.48000000"),
                "Multiply mg/dL by 59.48 to obtain µmol/L",
                "Uric acid molar mass 168.11 g/mol",
            ),
        ),
    ),
    # 6. Thyroid Function
    CanonicalTestSpec(
        code="TSH",
        name="TSH",
        category="Thyroid Function",
        category_slug="thyroid_function",
        standard_unit="mIU/L",
        value_type="numeric",
        loinc_code="3016-3",
        description="Thyroid stimulating hormone.",
        aliases=(
            AliasSpec("Thyroid Stimulating Hormone"),
            AliasSpec("Serum TSH"),
            AliasSpec("Thyrotropin"),
        ),
        conversions=(
            ConversionSpec(
                "uIU/mL",
                "mIU/L",
                Decimal("1.00000000"),
                "1 uIU/mL equals 1 mIU/L identically",
                "SI equivalent activity concentration (10^-6/10^-3 = 10^-3/1)",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="FT4",
        name="Free T4",
        category="Thyroid Function",
        category_slug="thyroid_function",
        standard_unit="ng/dL",
        value_type="numeric",
        loinc_code="3024-7",
        description="Unbound thyroxine in serum.",
        aliases=(
            AliasSpec("FT4"),
            AliasSpec("Free Thyroxine"),
        ),
    ),
    CanonicalTestSpec(
        code="FT3",
        name="Free T3",
        category="Thyroid Function",
        category_slug="thyroid_function",
        standard_unit="pg/mL",
        value_type="numeric",
        loinc_code="3051-0",
        description="Unbound triiodothyronine in serum.",
        aliases=(
            AliasSpec("FT3"),
            AliasSpec("Free Triiodothyronine"),
        ),
    ),
    # 7. Urine Analysis
    CanonicalTestSpec(
        code="URINE_PH",
        name="Urine pH",
        category="Urine Analysis",
        category_slug="urine_analysis",
        standard_unit="pH",
        value_type="numeric",
        loinc_code="5803-2",
        description="Acidity or alkalinity of urine specimen.",
        aliases=(
            AliasSpec("pH"),
            AliasSpec("Urine Reaction"),
        ),
    ),
    CanonicalTestSpec(
        code="URINE_SG",
        name="Urine Specific Gravity",
        category="Urine Analysis",
        category_slug="urine_analysis",
        standard_unit="ratio",
        value_type="numeric",
        loinc_code="5811-5",
        description="Density of urine relative to water.",
        aliases=(
            AliasSpec("Specific Gravity"),
            AliasSpec("Sp Gravity"),
            AliasSpec("SG"),
        ),
    ),
    CanonicalTestSpec(
        code="URINE_PROT",
        name="Urine Protein",
        category="Urine Analysis",
        category_slug="urine_analysis",
        standard_unit="qualitative",
        value_type="qualitative",
        loinc_code="5804-0",
        description="Qualitative urine dipstick protein observation.",
        aliases=(
            AliasSpec("Urine Albumin"),
            AliasSpec("Protein Urine"),
        ),
    ),
    CanonicalTestSpec(
        code="URINE_GLU",
        name="Urine Glucose",
        category="Urine Analysis",
        category_slug="urine_analysis",
        standard_unit="qualitative",
        value_type="qualitative",
        loinc_code="5792-7",
        description="Qualitative urine dipstick glucose observation.",
        aliases=(
            AliasSpec("Urine Sugar"),
            AliasSpec("Glucose Urine"),
        ),
    ),
    # 8. Electrolytes
    CanonicalTestSpec(
        code="NA",
        name="Sodium",
        category="Electrolytes",
        category_slug="electrolytes",
        standard_unit="mmol/L",
        value_type="numeric",
        loinc_code="2951-2",
        description="Serum sodium electrolyte concentration.",
        aliases=(
            AliasSpec("Na"),
            AliasSpec("Serum Sodium"),
        ),
        conversions=(
            ConversionSpec(
                "mEq/L",
                "mmol/L",
                Decimal("1.00000000"),
                "1 mEq/L equals 1 mmol/L for monovalent Na+",
                "Monovalent ion valence +1",
            ),
            ConversionSpec(
                "mmol/L",
                "mEq/L",
                Decimal("1.00000000"),
                "1 mmol/L equals 1 mEq/L for monovalent Na+",
                "Monovalent ion valence +1",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="K",
        name="Potassium",
        category="Electrolytes",
        category_slug="electrolytes",
        standard_unit="mmol/L",
        value_type="numeric",
        loinc_code="2823-3",
        description="Serum potassium electrolyte concentration.",
        aliases=(
            AliasSpec("K"),
            AliasSpec("Serum Potassium"),
        ),
        conversions=(
            ConversionSpec(
                "mEq/L",
                "mmol/L",
                Decimal("1.00000000"),
                "1 mEq/L equals 1 mmol/L for monovalent K+",
                "Monovalent ion valence +1",
            ),
            ConversionSpec(
                "mmol/L",
                "mEq/L",
                Decimal("1.00000000"),
                "1 mmol/L equals 1 mEq/L for monovalent K+",
                "Monovalent ion valence +1",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="CL",
        name="Chloride",
        category="Electrolytes",
        category_slug="electrolytes",
        standard_unit="mmol/L",
        value_type="numeric",
        loinc_code="2075-0",
        description="Serum chloride electrolyte concentration.",
        aliases=(
            AliasSpec("Cl"),
            AliasSpec("Serum Chloride"),
        ),
        conversions=(
            ConversionSpec(
                "mEq/L",
                "mmol/L",
                Decimal("1.00000000"),
                "1 mEq/L equals 1 mmol/L for monovalent Cl-",
                "Monovalent ion valence -1",
            ),
            ConversionSpec(
                "mmol/L",
                "mEq/L",
                Decimal("1.00000000"),
                "1 mmol/L equals 1 mEq/L for monovalent Cl-",
                "Monovalent ion valence -1",
            ),
        ),
    ),
    # 9. Inflammatory Markers
    CanonicalTestSpec(
        code="CRP",
        name="CRP",
        category="Inflammatory Markers",
        category_slug="inflammatory_markers",
        standard_unit="mg/L",
        value_type="numeric",
        loinc_code="1988-5",
        description="C-reactive protein concentration.",
        aliases=(
            AliasSpec("C-Reactive Protein"),
            AliasSpec("C Reactive Protein"),
            AliasSpec("CRP"),
        ),
        conversions=(
            ConversionSpec(
                "mg/dL",
                "mg/L",
                Decimal("10.00000000"),
                "Multiply mg/dL by 10 to obtain mg/L",
                "Exact SI volume scaling (1 L = 10 dL)",
            ),
            ConversionSpec(
                "mg/L",
                "mg/dL",
                Decimal("0.10000000"),
                "Multiply mg/L by 0.1 to obtain mg/dL",
                "Exact SI volume scaling",
            ),
        ),
    ),
    CanonicalTestSpec(
        code="ESR",
        name="ESR",
        category="Inflammatory Markers",
        category_slug="inflammatory_markers",
        standard_unit="mm/hr",
        value_type="numeric",
        loinc_code="4537-7",
        description="Erythrocyte sedimentation rate.",
        aliases=(
            AliasSpec("Erythrocyte Sedimentation Rate"),
        ),
    ),
)


def _seed_catalogue_pre_0021_core(db: Session) -> None:
    """Seed canonical units, tests, aliases, and conversions on pre-0021 schemas."""
    units_tbl = table(
        "lab_units",
        column("id", Uuid()),
        column("code", String),
        column("display_name", String),
        column("dimension", String),
        column("is_active", Boolean),
        column("created_at", DateTime(timezone=True)),
        column("updated_at", DateTime(timezone=True)),
    )
    params_tbl = table(
        "test_parameters",
        column("id", Uuid()),
        column("code", String),
        column("name", String),
        column("category", String),
        column("category_slug", String),
        column("loinc_code", String),
        column("value_type", String),
        column("standard_unit", String),
        column("description", Text),
        column("is_active", Boolean),
        column("created_at", DateTime(timezone=True)),
        column("updated_at", DateTime(timezone=True)),
    )
    aliases_tbl = table(
        "test_parameter_aliases",
        column("id", Uuid()),
        column("parameter_id", Uuid()),
        column("alias_name", String),
        column("normalized_alias", String),
        column("is_ambiguous", Boolean),
        column("match_priority", Integer),
        column("notes", String),
        column("created_at", DateTime(timezone=True)),
        column("updated_at", DateTime(timezone=True)),
    )
    conv_tbl = table(
        "unit_conversion_rules",
        column("id", Uuid()),
        column("parameter_id", Uuid()),
        column("from_unit", String),
        column("to_unit", String),
        column("multiplier", Numeric),
        column("offset_value", Numeric),
        column("formula_description", String),
        column("scientific_basis", String),
        column("is_active", Boolean),
        column("created_at", DateTime(timezone=True)),
        column("updated_at", DateTime(timezone=True)),
    )
    now = datetime.now(UTC)

    for unit_spec in SEED_UNITS:
        existing_id = db.scalar(select(units_tbl.c.id).where(units_tbl.c.code == unit_spec.code))
        if existing_id is None:
            db.execute(
                units_tbl.insert().values(
                    id=uuid.uuid4(),
                    code=unit_spec.code,
                    display_name=unit_spec.display_name,
                    dimension=unit_spec.dimension,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                )
            )

    for test_spec in SEED_CANONICAL_TESTS:
        param_id = db.scalar(
            select(params_tbl.c.id).where(
                (func.lower(params_tbl.c.code) == test_spec.code.lower())
                | (func.lower(params_tbl.c.name) == test_spec.name.lower())
            )
        )
        if param_id is None:
            param_id = uuid.uuid4()
            db.execute(
                params_tbl.insert().values(
                    id=param_id,
                    code=test_spec.code,
                    name=test_spec.name,
                    category=test_spec.category,
                    category_slug=test_spec.category_slug,
                    loinc_code=test_spec.loinc_code,
                    value_type=test_spec.value_type,
                    standard_unit=test_spec.standard_unit,
                    description=test_spec.description,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                )
            )

        seen_norms = set(
            db.scalars(
                select(aliases_tbl.c.normalized_alias).where(
                    aliases_tbl.c.parameter_id == param_id
                )
            ).all()
        )
        for alias_spec in test_spec.aliases:
            norm = normalize_test_label(alias_spec.alias_name)
            if not norm or norm in seen_norms:
                continue
            seen_norms.add(norm)
            db.execute(
                aliases_tbl.insert().values(
                    id=uuid.uuid4(),
                    parameter_id=param_id,
                    alias_name=alias_spec.alias_name,
                    normalized_alias=norm,
                    is_ambiguous=alias_spec.is_ambiguous,
                    match_priority=alias_spec.priority,
                    notes=alias_spec.notes,
                    created_at=now,
                    updated_at=now,
                )
            )

        for conv in test_spec.conversions:
            existing_conv = db.scalar(
                select(conv_tbl.c.id).where(
                    conv_tbl.c.parameter_id == param_id,
                    conv_tbl.c.from_unit == conv.from_unit,
                    conv_tbl.c.to_unit == conv.to_unit,
                )
            )
            if existing_conv is None:
                db.execute(
                    conv_tbl.insert().values(
                        id=uuid.uuid4(),
                        parameter_id=param_id,
                        from_unit=conv.from_unit,
                        to_unit=conv.to_unit,
                        multiplier=conv.multiplier,
                        offset_value=conv.offset_value,
                        formula_description=conv.formula_description,
                        scientific_basis=conv.scientific_basis,
                        is_active=True,
                        created_at=now,
                        updated_at=now,
                    )
                )

    db.flush()


def ensure_catalogue_seeded(db: Session) -> None:
    """Idempotently ensure global canonical units, tests, aliases, and conversion rules exist."""
    bind = db.get_bind()
    if bind is not None:
        tp_cols = {c["name"] for c in inspect(bind).get_columns("test_parameters")}
        if "organization_id" not in tp_cols:
            _seed_catalogue_pre_0021_core(db)
            return

    existing_unit_codes = set(db.scalars(select(LabUnit.code)).all())
    existing_param_codes = {
        code.lower()
        for code in db.scalars(
            select(TestParameter.code).where(TestParameter.organization_id.is_(None))
        ).all()
    }
    expected_rule_count = sum(len(spec.conversions) for spec in SEED_CANONICAL_TESTS)
    existing_rule_count = db.scalar(select(func.count(UnitConversionRule.id))) or 0
    if (
        all(u.code in existing_unit_codes for u in SEED_UNITS)
        and all(t.code.lower() in existing_param_codes for t in SEED_CANONICAL_TESTS)
        and existing_rule_count >= expected_rule_count
    ):
        return

    for unit_spec in SEED_UNITS:
        existing_unit = db.scalar(select(LabUnit).where(LabUnit.code == unit_spec.code))
        if existing_unit is None:
            db.add(
                LabUnit(
                    code=unit_spec.code,
                    display_name=unit_spec.display_name,
                    dimension=unit_spec.dimension,
                    is_active=True,
                )
            )

    db.flush()

    for test_spec in SEED_CANONICAL_TESTS:
        param = db.scalar(
            select(TestParameter).where(
                TestParameter.organization_id.is_(None),
                (func.lower(TestParameter.code) == test_spec.code.lower())
                | (func.lower(TestParameter.name) == test_spec.name.lower()),
            )
        )
        if param is None:
            param = TestParameter(
                organization_id=None,
                code=test_spec.code,
                name=test_spec.name,
                category=test_spec.category,
                category_slug=test_spec.category_slug,
                loinc_code=test_spec.loinc_code,
                value_type=test_spec.value_type,
                standard_unit=test_spec.standard_unit,
                description=test_spec.description,
                is_active=True,
            )
            db.add(param)
            db.flush()
        else:
            if not param.category_slug:
                param.category_slug = test_spec.category_slug
            if not param.loinc_code and test_spec.loinc_code:
                param.loinc_code = test_spec.loinc_code
            if not param.description and test_spec.description:
                param.description = test_spec.description

        # Add curated global aliases without touching tenant-scoped aliases.
        seen_norms_for_param: set[str] = {
            row
            for row in db.scalars(
                select(TestParameterAlias.normalized_alias).where(
                    TestParameterAlias.parameter_id == param.id,
                    TestParameterAlias.organization_id.is_(None),
                )
            ).all()
        }
        for alias_spec in test_spec.aliases:
            norm = normalize_test_label(alias_spec.alias_name)
            if not norm or norm in seen_norms_for_param:
                continue
            seen_norms_for_param.add(norm)
            db.add(
                TestParameterAlias(
                    organization_id=None,
                    parameter_id=param.id,
                    alias_name=alias_spec.alias_name,
                    normalized_alias=norm,
                    is_ambiguous=alias_spec.is_ambiguous,
                    match_priority=alias_spec.priority,
                    notes=alias_spec.notes,
                )
            )

        # Add analyte-specific unit conversion rules.
        for conv in test_spec.conversions:
            existing_rule = db.scalar(
                select(UnitConversionRule).where(
                    UnitConversionRule.parameter_id == param.id,
                    UnitConversionRule.from_unit == conv.from_unit,
                    UnitConversionRule.to_unit == conv.to_unit,
                )
            )
            if existing_rule is None:
                db.add(
                    UnitConversionRule(
                        parameter_id=param.id,
                        from_unit=conv.from_unit,
                        to_unit=conv.to_unit,
                        multiplier=conv.multiplier,
                        offset_value=conv.offset_value,
                        formula_description=conv.formula_description,
                        scientific_basis=conv.scientific_basis,
                        is_active=True,
                    )
                )

    db.flush()
