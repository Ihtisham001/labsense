"""Repository layer for canonical tests, aliases, units, conversions, and lab intervals."""

import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.lab_report import TestParameter
from app.models.test_catalogue import (
    LabReferenceInterval,
    LabUnit,
    TestParameterAlias,
    UnitConversionRule,
)


class TestCatalogueRepository:
    """Data-access helpers for the Laboratory Test Catalogue and Reference Intervals."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def list_categories(self) -> list[tuple[str | None, str, int]]:
        stmt = (
            select(
                TestParameter.category_slug,
                TestParameter.category,
                func.count(TestParameter.id),
            )
            .where(TestParameter.is_active.is_(True))
            .group_by(TestParameter.category_slug, TestParameter.category)
            .order_by(TestParameter.category.asc())
        )
        return [
            (slug, str(name), int(cnt))
            for slug, name, cnt in self.session.execute(stmt).all()
        ]

    def search_parameters(
        self,
        *,
        q: str | None = None,
        normalized_q: str | None = None,
        category_slug: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[TestParameter], int]:
        stmt = select(TestParameter).where(TestParameter.is_active.is_(True))
        if category_slug:
            cleaned_cat = category_slug.strip().lower()
            stmt = stmt.where(
                or_(
                    func.lower(func.coalesce(TestParameter.category_slug, "")) == cleaned_cat,
                    func.lower(TestParameter.category) == cleaned_cat,
                )
            )

        if q and q.strip():
            like_pattern = f"%{q.strip().lower()}%"
            norm_pattern = f"%{normalized_q}%" if normalized_q else like_pattern
            alias_param_ids = select(TestParameterAlias.parameter_id).where(
                or_(
                    func.lower(TestParameterAlias.alias_name).like(like_pattern),
                    func.lower(TestParameterAlias.normalized_alias).like(norm_pattern),
                )
            )
            stmt = stmt.where(
                or_(
                    func.lower(TestParameter.name).like(like_pattern),
                    func.lower(TestParameter.code).like(like_pattern),
                    TestParameter.id.in_(alias_param_ids),
                )
            )

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = int(self.session.scalar(count_stmt) or 0)

        paged = (
            stmt.order_by(TestParameter.category.asc(), TestParameter.name.asc())
            .offset(offset)
            .limit(limit)
        )
        items = list(self.session.scalars(paged).all())
        return items, total

    def get_parameter_by_id(self, parameter_id: uuid.UUID) -> TestParameter | None:
        return self.session.scalar(select(TestParameter).where(TestParameter.id == parameter_id))

    def get_parameter_by_code_or_name(self, *, code: str, name: str) -> TestParameter | None:
        return self.session.scalar(
            select(TestParameter).where(
                or_(
                    func.lower(TestParameter.code) == code.strip().lower(),
                    func.lower(TestParameter.name) == name.strip().lower(),
                )
            )
        )

    def find_exact_parameter_by_label(
        self, *, raw_label: str, normalized_label: str
    ) -> list[TestParameter]:
        stmt = select(TestParameter).where(
            TestParameter.is_active.is_(True),
            or_(
                func.lower(TestParameter.code) == raw_label.strip().lower(),
                func.lower(TestParameter.name) == raw_label.strip().lower(),
                func.lower(TestParameter.name) == normalized_label,
            ),
        )
        return list(self.session.scalars(stmt).all())

    def list_aliases_for_parameter(self, parameter_id: uuid.UUID) -> list[TestParameterAlias]:
        stmt = (
            select(TestParameterAlias)
            .where(TestParameterAlias.parameter_id == parameter_id)
            .order_by(TestParameterAlias.match_priority.asc(), TestParameterAlias.alias_name.asc())
        )
        return list(self.session.scalars(stmt).all())

    def find_aliases_by_normalized(
        self, normalized_alias: str
    ) -> list[tuple[TestParameterAlias, TestParameter]]:
        stmt = (
            select(TestParameterAlias, TestParameter)
            .join(TestParameter, TestParameterAlias.parameter_id == TestParameter.id)
            .where(
                TestParameter.is_active.is_(True),
                TestParameterAlias.normalized_alias == normalized_alias,
            )
            .order_by(TestParameterAlias.match_priority.asc(), TestParameter.name.asc())
        )
        return list(self.session.execute(stmt).all())

    def search_aliases(
        self, *, q: str | None = None, normalized_q: str | None = None, limit: int = 100
    ) -> list[tuple[TestParameterAlias, TestParameter]]:
        stmt = (
            select(TestParameterAlias, TestParameter)
            .join(TestParameter, TestParameterAlias.parameter_id == TestParameter.id)
            .where(TestParameter.is_active.is_(True))
        )
        if q and q.strip():
            like_pattern = f"%{q.strip().lower()}%"
            norm_pattern = f"%{normalized_q}%" if normalized_q else like_pattern
            stmt = stmt.where(
                or_(
                    func.lower(TestParameterAlias.alias_name).like(like_pattern),
                    func.lower(TestParameterAlias.normalized_alias).like(norm_pattern),
                    func.lower(TestParameter.name).like(like_pattern),
                    func.lower(TestParameter.code).like(like_pattern),
                )
            )
        stmt = stmt.order_by(
            TestParameterAlias.alias_name.asc(), TestParameter.name.asc()
        ).limit(limit)
        return list(self.session.execute(stmt).all())

    def list_active_parameters(self) -> list[TestParameter]:
        stmt = select(TestParameter).where(TestParameter.is_active.is_(True))
        return list(self.session.scalars(stmt).all())

    def list_units(self) -> list[LabUnit]:
        stmt = select(LabUnit).where(LabUnit.is_active.is_(True)).order_by(LabUnit.code.asc())
        return list(self.session.scalars(stmt).all())

    def list_conversion_rules(
        self, *, parameter_id: uuid.UUID | None = None
    ) -> list[tuple[UnitConversionRule, TestParameter]]:
        stmt = (
            select(UnitConversionRule, TestParameter)
            .join(TestParameter, UnitConversionRule.parameter_id == TestParameter.id)
            .where(UnitConversionRule.is_active.is_(True))
        )
        if parameter_id is not None:
            stmt = stmt.where(UnitConversionRule.parameter_id == parameter_id)
        stmt = stmt.order_by(TestParameter.name.asc(), UnitConversionRule.from_unit.asc())
        return list(self.session.execute(stmt).all())

    def find_conversion_rule(
        self, *, parameter_id: uuid.UUID, from_unit: str, to_unit: str
    ) -> UnitConversionRule | None:
        stmt = select(UnitConversionRule).where(
            UnitConversionRule.parameter_id == parameter_id,
            UnitConversionRule.is_active.is_(True),
            func.lower(UnitConversionRule.from_unit) == from_unit.strip().lower(),
            func.lower(UnitConversionRule.to_unit) == to_unit.strip().lower(),
        )
        return self.session.scalar(stmt)

    def list_reference_intervals_for_org(
        self,
        *,
        organization_id: uuid.UUID,
        parameter_id: uuid.UUID | None = None,
        include_inactive: bool = False,
    ) -> list[tuple[LabReferenceInterval, TestParameter]]:
        stmt = (
            select(LabReferenceInterval, TestParameter)
            .join(TestParameter, LabReferenceInterval.parameter_id == TestParameter.id)
            .where(LabReferenceInterval.organization_id == organization_id)
        )
        if parameter_id is not None:
            stmt = stmt.where(LabReferenceInterval.parameter_id == parameter_id)
        if not include_inactive:
            stmt = stmt.where(LabReferenceInterval.is_active.is_(True))
        stmt = stmt.order_by(
            TestParameter.name.asc(),
            LabReferenceInterval.laboratory_name.asc(),
            LabReferenceInterval.sex_applicability.asc(),
        )
        return list(self.session.execute(stmt).all())

    def get_reference_interval_by_id(
        self, interval_id: uuid.UUID
    ) -> LabReferenceInterval | None:
        return self.session.scalar(
            select(LabReferenceInterval).where(LabReferenceInterval.id == interval_id)
        )
