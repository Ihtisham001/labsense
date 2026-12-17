"""Laboratory test catalogue models: aliases, units, analyte conversions, reference intervals."""

import uuid
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class TestParameterAlias(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Alternative laboratory report label mapped globally or per-organization."""

    __tablename__ = "test_parameter_aliases"
    __table_args__ = (
        Index(
            "uq_test_param_alias_global_norm",
            "parameter_id",
            "normalized_alias",
            unique=True,
            postgresql_where=text("organization_id IS NULL"),
            sqlite_where=text("organization_id IS NULL"),
        ),
        Index(
            "uq_test_param_alias_org_norm",
            "organization_id",
            "parameter_id",
            "normalized_alias",
            unique=True,
            postgresql_where=text("organization_id IS NOT NULL"),
            sqlite_where=text("organization_id IS NOT NULL"),
        ),
    )

    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    parameter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("test_parameters.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    alias_name: Mapped[str] = mapped_column(String(160), nullable=False)
    normalized_alias: Mapped[str] = mapped_column(String(160), index=True, nullable=False)
    is_ambiguous: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    match_priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    notes: Mapped[str | None] = mapped_column(String(255), nullable=True)

    organization = relationship("Organization")
    parameter = relationship("TestParameter", back_populates="aliases")


class TestParameterOrgOverride(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Organization-specific display/unit preferences over a global TestParameter."""

    __tablename__ = "test_parameter_org_overrides"
    __table_args__ = (
        Index(
            "uq_test_param_org_override_org_param",
            "organization_id",
            "parameter_id",
            unique=True,
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    parameter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("test_parameters.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    custom_display_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    custom_category: Mapped[str | None] = mapped_column(String(80), nullable=True)
    preferred_unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_hidden: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    organization = relationship("Organization")
    parameter = relationship("TestParameter", back_populates="org_overrides")


class LabUnit(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Canonical laboratory unit catalogue entry."""

    __tablename__ = "lab_units"

    code: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    dimension: Mapped[str] = mapped_column(String(48), index=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class UnitConversionRule(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Analyte-specific scientifically validated unit conversion rule."""

    __tablename__ = "unit_conversion_rules"
    __table_args__ = (
        Index(
            "uq_unit_conv_param_from_to",
            "parameter_id",
            "from_unit",
            "to_unit",
            unique=True,
        ),
    )

    parameter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("test_parameters.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    from_unit: Mapped[str] = mapped_column(String(64), nullable=False)
    to_unit: Mapped[str] = mapped_column(String(64), nullable=False)
    multiplier: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    offset_value: Mapped[Decimal] = mapped_column(
        Numeric(18, 8), nullable=False, default=Decimal("0")
    )
    formula_description: Mapped[str] = mapped_column(String(255), nullable=False)
    scientific_basis: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    parameter = relationship("TestParameter", back_populates="conversion_rules")


class LabReferenceInterval(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Laboratory- and tenant-specific reference interval (distinct from clinical diagnosis)."""

    __tablename__ = "lab_reference_intervals"
    __table_args__ = (
        Index("ix_lab_ref_intervals_org_param", "organization_id", "parameter_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    parameter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("test_parameters.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    laboratory_name: Mapped[str] = mapped_column(String(180), nullable=False)
    unit: Mapped[str] = mapped_column(String(64), nullable=False)
    interval_type: Mapped[str] = mapped_column(
        String(40), nullable=False, default="lab_reference_interval"
    )
    sex_applicability: Mapped[str] = mapped_column(String(24), nullable=False, default="all")
    age_min_years: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    age_max_years: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    reference_low: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    reference_high: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    reference_text: Mapped[str | None] = mapped_column(String(200), nullable=True)
    source_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    parameter = relationship("TestParameter", back_populates="reference_intervals")
