"""Repository layer for canonical tests, aliases, units, conversions, and lab intervals."""

import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.lab_report import TestParameter
from app.models.test_catalogue import (
    LabReferenceInterval,
    LabUnit,
    TestParameterAlias,
    TestParameterOrgOverride,
    UnitConversionRule,
)


class TestCatalogueRepository:
    """Data-access helpers for the Laboratory Test Catalogue and Reference Intervals."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _param_scope_filter(organization_id: uuid.UUID | None):
        if organization_id is None:
            return TestParameter.organization_id.is_(None)
        return or_(
            TestParameter.organization_id.is_(None),
            TestParameter.organization_id == organization_id,
        )

    @staticmethod
    def _alias_scope_filter(organization_id: uuid.UUID | None):
        if organization_id is None:
            return TestParameterAlias.organization_id.is_(None)
        return or_(
            TestParameterAlias.organization_id.is_(None),
            TestParameterAlias.organization_id == organization_id,
        )

    def list_categories(
        self, *, organization_id: uuid.UUID | None = None
    ) -> list[tuple[str | None, str, int]]:
        stmt = (
            select(
                TestParameter.category_slug,
                TestParameter.category,
                func.count(TestParameter.id),
            )
            .where(
                TestParameter.is_active.is_(True),
                self._param_scope_filter(organization_id),
            )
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
        organization_id: uuid.UUID | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[TestParameter], int]:
        stmt = select(TestParameter).where(
            TestParameter.is_active.is_(True),
            self._param_scope_filter(organization_id),
        )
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
                self._alias_scope_filter(organization_id),
                or_(
                    func.lower(TestParameterAlias.alias_name).like(like_pattern),
                    func.lower(TestParameterAlias.normalized_alias).like(norm_pattern),
                ),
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

    def get_parameter_by_id(
        self, parameter_id: uuid.UUID, *, for_update: bool = False
    ) -> TestParameter | None:
        stmt = select(TestParameter).where(TestParameter.id == parameter_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def get_parameter_by_code_or_name(
        self,
        *,
        code: str,
        name: str,
        organization_id: uuid.UUID | None = None,
    ) -> TestParameter | None:
        stmt = select(TestParameter).where(
            self._param_scope_filter(organization_id),
            or_(
                func.lower(TestParameter.code) == code.strip().lower(),
                func.lower(TestParameter.name) == name.strip().lower(),
            ),
        )
        return self.session.scalar(stmt)

    def find_exact_parameter_by_label(
        self,
        *,
        raw_label: str,
        normalized_label: str,
        organization_id: uuid.UUID | None = None,
    ) -> list[TestParameter]:
        stmt = select(TestParameter).where(
            TestParameter.is_active.is_(True),
            self._param_scope_filter(organization_id),
            or_(
                func.lower(TestParameter.code) == raw_label.strip().lower(),
                func.lower(TestParameter.name) == raw_label.strip().lower(),
                func.lower(TestParameter.name) == normalized_label,
            ),
        )
        return list(self.session.scalars(stmt).all())

    def list_aliases_for_parameter(
        self,
        parameter_id: uuid.UUID,
        *,
        organization_id: uuid.UUID | None = None,
    ) -> list[TestParameterAlias]:
        stmt = (
            select(TestParameterAlias)
            .where(
                TestParameterAlias.parameter_id == parameter_id,
                self._alias_scope_filter(organization_id),
            )
            .order_by(TestParameterAlias.match_priority.asc(), TestParameterAlias.alias_name.asc())
        )
        return list(self.session.scalars(stmt).all())

    def find_alias_in_scope(
        self,
        *,
        parameter_id: uuid.UUID,
        normalized_alias: str,
        organization_id: uuid.UUID | None,
    ) -> TestParameterAlias | None:
        org_pred = (
            TestParameterAlias.organization_id.is_(None)
            if organization_id is None
            else TestParameterAlias.organization_id == organization_id
        )
        return self.session.scalar(
            select(TestParameterAlias).where(
                TestParameterAlias.parameter_id == parameter_id,
                TestParameterAlias.normalized_alias == normalized_alias,
                org_pred,
            )
        )

    def find_aliases_by_normalized(
        self,
        normalized_alias: str,
        *,
        organization_id: uuid.UUID | None = None,
    ) -> list[tuple[TestParameterAlias, TestParameter]]:
        stmt = (
            select(TestParameterAlias, TestParameter)
            .join(TestParameter, TestParameterAlias.parameter_id == TestParameter.id)
            .where(
                TestParameter.is_active.is_(True),
                self._param_scope_filter(organization_id),
                self._alias_scope_filter(organization_id),
                TestParameterAlias.normalized_alias == normalized_alias,
            )
            .order_by(TestParameterAlias.match_priority.asc(), TestParameter.name.asc())
        )
        return list(self.session.execute(stmt).all())

    def search_aliases(
        self,
        *,
        q: str | None = None,
        normalized_q: str | None = None,
        organization_id: uuid.UUID | None = None,
        limit: int = 100,
    ) -> list[tuple[TestParameterAlias, TestParameter]]:
        stmt = (
            select(TestParameterAlias, TestParameter)
            .join(TestParameter, TestParameterAlias.parameter_id == TestParameter.id)
            .where(
                TestParameter.is_active.is_(True),
                self._param_scope_filter(organization_id),
                self._alias_scope_filter(organization_id),
            )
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

    def list_active_parameters(
        self, *, organization_id: uuid.UUID | None = None
    ) -> list[TestParameter]:
        stmt = select(TestParameter).where(
            TestParameter.is_active.is_(True),
            self._param_scope_filter(organization_id),
        )
        return list(self.session.scalars(stmt).all())

    def get_org_override(
        self,
        *,
        organization_id: uuid.UUID,
        parameter_id: uuid.UUID,
        for_update: bool = False,
    ) -> TestParameterOrgOverride | None:
        stmt = select(TestParameterOrgOverride).where(
            TestParameterOrgOverride.organization_id == organization_id,
            TestParameterOrgOverride.parameter_id == parameter_id,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def list_org_overrides_for_org(
        self,
        *,
        organization_id: uuid.UUID,
        parameter_ids: list[uuid.UUID] | None = None,
    ) -> dict[uuid.UUID, TestParameterOrgOverride]:
        stmt = select(TestParameterOrgOverride).where(
            TestParameterOrgOverride.organization_id == organization_id
        )
        if parameter_ids:
            stmt = stmt.where(TestParameterOrgOverride.parameter_id.in_(parameter_ids))
        rows = self.session.scalars(stmt).all()
        return {row.parameter_id: row for row in rows}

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
