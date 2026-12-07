"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import {
  ApiRequestError,
  createLabReferenceInterval,
  deactivateLabReferenceInterval,
  fetchCanonicalTestDetail,
  fetchLabUnits,
  fetchTestCategories,
  searchCanonicalTests,
} from "@/lib/api";
import type {
  CanonicalTestDetail,
  CanonicalTestSummary,
  LabUnitRecord,
  TestCategoryRecord,
} from "@/types/labsense";

const STAFF_INTERVAL_ROLES = new Set(["org_admin", "doctor", "laboratory_staff"]);

export default function CataloguePage() {
  const { user, activeOrganization, isLoading: isAuthLoading } = useTenantContext();

  const [categories, setCategories] = useState<TestCategoryRecord[]>([]);
  const [selectedCategory, setSelectedCategory] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");

  const [tests, setTests] = useState<CanonicalTestSummary[]>([]);
  const [totalTests, setTotalTests] = useState(0);
  const [isLoadingList, setIsLoadingList] = useState(false);

  const [selectedTestId, setSelectedTestId] = useState<string | null>(null);
  const [detail, setDetail] = useState<CanonicalTestDetail | null>(null);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [units, setUnits] = useState<LabUnitRecord[]>([]);
  const [showUnitsDrawer, setShowUnitsDrawer] = useState(false);

  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [feedbackMessage, setFeedbackMessage] = useState<string | null>(null);

  // Reference interval creation form state (authorized clinical/org staff only).
  const [labName, setLabName] = useState("");
  const [intervalUnit, setIntervalUnit] = useState("");
  const [sexApplicability, setSexApplicability] = useState<"all" | "female" | "male" | "other">(
    "all",
  );
  const [ageMin, setAgeMin] = useState("");
  const [ageMax, setAgeMax] = useState("");
  const [refLow, setRefLow] = useState("");
  const [refHigh, setRefHigh] = useState("");
  const [refText, setRefText] = useState("");
  const [sourceNote, setSourceNote] = useState("");
  const [isSavingInterval, setIsSavingInterval] = useState(false);

  const canManageIntervals = Boolean(
    user &&
      user.role !== "patient" &&
      activeOrganization &&
      STAFF_INTERVAL_ROLES.has(activeOrganization.membership_role),
  );

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedQuery(searchInput), 200);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    if (!user) {
      return;
    }
    const controller = new AbortController();
    Promise.all([
      fetchTestCategories(controller.signal),
      fetchLabUnits(controller.signal),
    ])
      .then(([catRows, unitRows]) => {
        setCategories(catRows);
        setUnits(unitRows);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setErrorMessage(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to load laboratory test catalogue metadata.",
        );
      });
    return () => controller.abort();
  }, [user]);

  const activeOrgId = activeOrganization?.id ?? null;

  useEffect(() => {
    if (!user) {
      return;
    }
    const controller = new AbortController();
    async function runSearch() {
      setIsLoadingList(true);
      setErrorMessage(null);
      try {
        const res = await searchCanonicalTests(
          { q: debouncedQuery, categorySlug: selectedCategory, limit: 100 },
          controller.signal,
        );
        setTests(res.items);
        setTotalTests(res.total);
        if (res.items.length > 0) {
          const firstId = res.items[0]?.id ?? null;
          setSelectedTestId((prev) =>
            prev && res.items.some((t) => t.id === prev) ? prev : firstId,
          );
        } else {
          setSelectedTestId(null);
          setDetail(null);
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setErrorMessage(
          err instanceof ApiRequestError ? err.message : "Failed to search test catalogue.",
        );
      } finally {
        setIsLoadingList(false);
      }
    }
    void runSearch();

    return () => controller.abort();
  }, [user, debouncedQuery, selectedCategory]);

  const loadDetail = useCallback(
    async (parameterId: string, signal?: AbortSignal) => {
      try {
        const res = await fetchCanonicalTestDetail(
          parameterId,
          activeOrgId,
          signal,
        );
        setDetail(res);
        setIntervalUnit(res.standard_unit);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setErrorMessage(
          err instanceof ApiRequestError ? err.message : "Failed to load canonical test detail.",
        );
      } finally {
        setIsLoadingDetail(false);
      }
    },
    [activeOrgId],
  );

  useEffect(() => {
    if (!user || !selectedTestId) {
      return;
    }
    const controller = new AbortController();
    Promise.resolve()
      .then(() => {
        if (!controller.signal.aborted) {
          setIsLoadingDetail(true);
          return loadDetail(selectedTestId, controller.signal);
        }
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [user, selectedTestId, loadDetail]);

  const handleCreateInterval = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!detail || !activeOrganization) {
      return;
    }
    setIsSavingInterval(true);
    setErrorMessage(null);
    setFeedbackMessage(null);
    try {
      await createLabReferenceInterval(
        {
          parameter_id: detail.id,
          laboratory_name: labName.trim(),
          unit: intervalUnit.trim() || detail.standard_unit,
          sex_applicability: sexApplicability,
          age_min_years: ageMin.trim() ? Number(ageMin) : null,
          age_max_years: ageMax.trim() ? Number(ageMax) : null,
          reference_low: refLow.trim() ? Number(refLow) : null,
          reference_high: refHigh.trim() ? Number(refHigh) : null,
          reference_text: refText.trim() || null,
          source_note: sourceNote.trim() || null,
        },
        activeOrganization.id,
      );
      setLabName("");
      setAgeMin("");
      setAgeMax("");
      setRefLow("");
      setRefHigh("");
      setRefText("");
      setSourceNote("");
      setFeedbackMessage(
        `Added laboratory reference interval for ${detail.name} under ${activeOrganization.name}.`,
      );
      await loadDetail(detail.id);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Unable to create laboratory reference interval.",
      );
    } finally {
      setIsSavingInterval(false);
    }
  };

  const handleDeactivateInterval = async (intervalId: string) => {
    if (!detail || !activeOrganization) {
      return;
    }
    setErrorMessage(null);
    setFeedbackMessage(null);
    try {
      await deactivateLabReferenceInterval(intervalId, activeOrganization.id);
      setFeedbackMessage("Deactivated laboratory reference interval.");
      await loadDetail(detail.id);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Unable to deactivate reference interval.",
      );
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Laboratory Test Catalogue
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Canonical laboratory analytes, standardized alias resolution, analyte-specific unit
            conversions, and tenant-scoped laboratory reference intervals.
          </p>
        </div>

        <button
          type="button"
          onClick={() => setShowUnitsDrawer((prev) => !prev)}
          className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          {showUnitsDrawer ? "Hide Unit Catalogue" : `Supported Units (${units.length})`}
        </button>
      </div>

      {!isAuthLoading && !user ? (
        <Card className="p-6">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div>
              <h2 className="text-sm font-semibold text-slate-900">Sign in required</h2>
              <p className="mt-1 text-xs text-slate-600">
                Sign in with an active LabSense account to browse the Laboratory Test Catalogue and
                organization-scoped reference intervals.
              </p>
            </div>
            <Link
              href="/login"
              className="rounded-lg bg-teal-700 px-4 py-2 text-xs font-medium text-white hover:bg-teal-800"
            >
              Sign In
            </Link>
          </div>
        </Card>
      ) : (
        <>
          {showUnitsDrawer && units.length > 0 ? (
            <Card className="p-4">
              <h2 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-700">
                Standardized Laboratory Units ({units.length})
              </h2>
              <div className="grid gap-2 sm:grid-cols-3 lg:grid-cols-4">
                {units.map((u) => (
                  <div
                    key={u.id}
                    className="rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-xs"
                  >
                    <div className="font-mono font-semibold text-slate-900">{u.code}</div>
                    <div className="text-slate-600">{u.display_name}</div>
                    <div className="text-[10px] text-slate-400">{u.dimension}</div>
                  </div>
                ))}
              </div>
            </Card>
          ) : null}

          <Card className="p-4">
            <div className="flex flex-col gap-3">
              <div className="flex flex-wrap items-center gap-3">
                <input
                  type="search"
                  aria-label="Search canonical tests or aliases"
                  value={searchInput}
                  onChange={(e) => setSearchInput(e.target.value)}
                  placeholder="Search canonical test, code, or alias (e.g., SGPT, FBS, Hb, TLC)..."
                  className="min-w-64 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-teal-600 focus:outline-none"
                />
                <span className="text-xs text-slate-500">
                  {totalTests} canonical {totalTests === 1 ? "test" : "tests"}
                </span>
              </div>

              <div className="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  onClick={() => setSelectedCategory("")}
                  className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                    selectedCategory === ""
                      ? "bg-teal-700 text-white"
                      : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                  }`}
                >
                  All Categories
                </button>
                {categories.map((cat) => (
                  <button
                    key={cat.slug}
                    type="button"
                    onClick={() => setSelectedCategory(cat.slug)}
                    className={`rounded-full px-3 py-1 text-xs font-medium transition-colors ${
                      selectedCategory === cat.slug
                        ? "bg-teal-700 text-white"
                        : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                    }`}
                  >
                    {cat.name} ({cat.test_count})
                  </button>
                ))}
              </div>
            </div>
          </Card>

          {errorMessage ? (
            <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">
              {errorMessage}
            </div>
          ) : null}
          {feedbackMessage ? (
            <div className="rounded-lg border border-teal-200 bg-teal-50 px-4 py-2.5 text-xs text-teal-900">
              {feedbackMessage}
            </div>
          ) : null}

          <div className="grid gap-6 lg:grid-cols-12">
            <Card className="overflow-hidden lg:col-span-7">
              {isLoadingList ? (
                <p className="p-5 text-xs text-slate-500">Loading canonical laboratory tests...</p>
              ) : tests.length === 0 ? (
                <p className="p-5 text-xs text-slate-500">
                  No canonical tests match your current search or category filter.
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                    <thead className="bg-slate-50 text-slate-600">
                      <tr>
                        <th className="px-4 py-2.5 font-medium">Canonical Test</th>
                        <th className="px-4 py-2.5 font-medium">Category</th>
                        <th className="px-4 py-2.5 font-medium">Standard Unit</th>
                        <th className="px-4 py-2.5 font-medium">Aliases & Rules</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 bg-white">
                      {tests.map((test) => {
                        const selected = test.id === selectedTestId;
                        return (
                          <tr
                            key={test.id}
                            onClick={() => setSelectedTestId(test.id)}
                            className={`cursor-pointer transition-colors ${
                              selected ? "bg-teal-50/70" : "hover:bg-slate-50"
                            }`}
                          >
                            <td className="px-4 py-3">
                              <div className="font-semibold text-slate-900">{test.name}</div>
                              <div className="mt-0.5 font-mono text-[11px] text-slate-500">
                                {test.code}
                                {test.loinc_code ? ` · LOINC ${test.loinc_code}` : ""}
                              </div>
                            </td>
                            <td className="px-4 py-3">
                              <Badge variant="neutral">{test.category}</Badge>
                            </td>
                            <td className="px-4 py-3 font-mono text-slate-800">
                              {test.standard_unit}
                            </td>
                            <td className="px-4 py-3 text-slate-600">
                              <div className="max-w-xs truncate">
                                {test.aliases.length > 0 ? test.aliases.join(", ") : "—"}
                              </div>
                              {test.conversion_rule_count > 0 ? (
                                <span className="text-[10px] font-medium text-teal-700">
                                  {test.conversion_rule_count} unit conversion rule(s)
                                </span>
                              ) : null}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>

            <Card className="p-5 lg:col-span-5">
              {!detail ? (
                <p className="text-xs text-slate-500">
                  {isLoadingDetail
                    ? "Loading canonical analyte details..."
                    : "Select a canonical laboratory test to inspect aliases, conversion rules, and organization intervals."}
                </p>
              ) : (
                <div className="space-y-5">
                  <div className="border-b border-slate-200 pb-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h2 className="text-base font-semibold text-slate-900">{detail.name}</h2>
                      <Badge variant="info">{detail.code}</Badge>
                    </div>
                    <div className="mt-1 flex flex-wrap gap-2 text-xs text-slate-600">
                      <span>{detail.category}</span>
                      <span>·</span>
                      <span>
                        Standard Unit:{" "}
                        <strong className="font-mono text-slate-900">{detail.standard_unit}</strong>
                      </span>
                      <span>·</span>
                      <span>Type: {detail.value_type}</span>
                    </div>
                    {detail.description ? (
                      <p className="mt-2 text-xs text-slate-600">{detail.description}</p>
                    ) : null}
                  </div>

                  <div className="rounded-md border border-amber-200 bg-amber-50/70 px-3 py-2 text-[11px] text-amber-900">
                    {detail.clinical_threshold_disclaimer}
                  </div>

                  <div>
                    <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-700">
                      Recognized Aliases ({detail.alias_records.length})
                    </h3>
                    {detail.alias_records.length === 0 ? (
                      <p className="mt-1 text-xs text-slate-500">No aliases registered.</p>
                    ) : (
                      <div className="mt-2 flex flex-wrap gap-1.5">
                        {detail.alias_records.map((alias) => (
                          <span
                            key={alias.id}
                            title={alias.notes || undefined}
                            className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs ${
                              alias.is_ambiguous
                                ? "border-amber-300 bg-amber-50 text-amber-900"
                                : "border-slate-200 bg-slate-50 text-slate-700"
                            }`}
                          >
                            {alias.alias_name}
                            {alias.is_ambiguous ? (
                              <span className="text-[10px] font-semibold text-amber-700">
                                (Ambiguous)
                              </span>
                            ) : null}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>

                  <div>
                    <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-700">
                      Analyte-Specific Unit Conversion Rules ({detail.conversion_rules.length})
                    </h3>
                    {detail.conversion_rules.length === 0 ? (
                      <p className="mt-1 text-xs text-slate-500">
                        No numeric conversion rules defined for this analyte. Reported units are
                        preserved verbatim.
                      </p>
                    ) : (
                      <div className="mt-2 space-y-2">
                        {detail.conversion_rules.map((rule) => (
                          <div
                            key={rule.id}
                            className="rounded-md border border-slate-200 bg-slate-50 p-2.5 text-xs"
                          >
                            <div className="font-mono font-semibold text-slate-900">
                              {rule.from_unit} → {rule.to_unit}
                            </div>
                            <div className="mt-0.5 text-slate-700">{rule.formula_description}</div>
                            <div className="mt-0.5 text-[11px] text-slate-500">
                              Basis: {rule.scientific_basis}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>

                  <div className="border-t border-slate-200 pt-4">
                    <div className="flex items-center justify-between gap-2">
                      <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-700">
                        Laboratory Reference Intervals
                      </h3>
                      {activeOrganization ? (
                        <span className="text-[11px] text-slate-500">{activeOrganization.name}</span>
                      ) : null}
                    </div>

                    {!activeOrganization ? (
                      <p className="mt-1.5 text-xs text-slate-500">
                        Select an active organization in the top bar to view or manage
                        laboratory-specific reference intervals.
                      </p>
                    ) : (
                      <div className="mt-2 space-y-3">
                        {detail.reference_intervals.length === 0 ? (
                          <p className="text-xs text-slate-500">
                            No organization-specific reference intervals defined yet for{" "}
                            {detail.name}.
                          </p>
                        ) : (
                          <div className="space-y-2">
                            {detail.reference_intervals.map((iv) => (
                              <div
                                key={iv.id}
                                className="flex items-start justify-between gap-2 rounded-md border border-slate-200 bg-white p-2.5 text-xs"
                              >
                                <div>
                                  <div className="font-medium text-slate-900">
                                    {iv.laboratory_name}
                                  </div>
                                  <div className="mt-0.5 font-mono text-slate-800">
                                    {iv.reference_text ||
                                      `${iv.reference_low ?? "—"} – ${iv.reference_high ?? "—"}`}{" "}
                                    {iv.unit}
                                  </div>
                                  <div className="mt-0.5 text-[11px] text-slate-500">
                                    Sex: {iv.sex_applicability}
                                    {iv.age_min_years !== null || iv.age_max_years !== null
                                      ? ` · Age ${iv.age_min_years ?? "0"}–${iv.age_max_years ?? "∞"} yrs`
                                      : ""}
                                  </div>
                                  {iv.source_note ? (
                                    <div className="mt-0.5 text-[11px] text-slate-400">
                                      {iv.source_note}
                                    </div>
                                  ) : null}
                                </div>
                                {canManageIntervals ? (
                                  <button
                                    type="button"
                                    onClick={() => void handleDeactivateInterval(iv.id)}
                                    className="rounded border border-slate-300 px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-100"
                                  >
                                    Remove
                                  </button>
                                ) : null}
                              </div>
                            ))}
                          </div>
                        )}

                        {canManageIntervals ? (
                          <form
                            onSubmit={(e) => void handleCreateInterval(e)}
                            className="space-y-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs"
                          >
                            <div className="font-semibold text-slate-800">
                              Add Lab-Specific Reference Interval
                            </div>
                            <input
                              type="text"
                              required
                              aria-label="Laboratory name"
                              value={labName}
                              onChange={(e) => setLabName(e.target.value)}
                              placeholder="Laboratory / Analyzer Name"
                              className="w-full rounded border border-slate-300 bg-white px-2.5 py-1.5"
                            />
                            <div className="grid grid-cols-2 gap-2">
                              <input
                                type="text"
                                required
                                aria-label="Interval unit"
                                value={intervalUnit}
                                onChange={(e) => setIntervalUnit(e.target.value)}
                                placeholder="Unit (e.g., mg/dL)"
                                className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                              />
                              <select
                                aria-label="Sex applicability"
                                value={sexApplicability}
                                onChange={(e) =>
                                  setSexApplicability(
                                    e.target.value as "all" | "female" | "male" | "other",
                                  )
                                }
                                className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                              >
                                <option value="all">Sex: All</option>
                                <option value="female">Sex: Female</option>
                                <option value="male">Sex: Male</option>
                                <option value="other">Sex: Other</option>
                              </select>
                            </div>
                            <div className="grid grid-cols-2 gap-2">
                              <input
                                type="number"
                                step="any"
                                aria-label="Reference low"
                                value={refLow}
                                onChange={(e) => setRefLow(e.target.value)}
                                placeholder="Low bound"
                                className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                              />
                              <input
                                type="number"
                                step="any"
                                aria-label="Reference high"
                                value={refHigh}
                                onChange={(e) => setRefHigh(e.target.value)}
                                placeholder="High bound"
                                className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                              />
                            </div>
                            <div className="grid grid-cols-2 gap-2">
                              <input
                                type="number"
                                step="any"
                                min="0"
                                aria-label="Minimum age"
                                value={ageMin}
                                onChange={(e) => setAgeMin(e.target.value)}
                                placeholder="Min age (yrs, optional)"
                                className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                              />
                              <input
                                type="number"
                                step="any"
                                min="0"
                                aria-label="Maximum age"
                                value={ageMax}
                                onChange={(e) => setAgeMax(e.target.value)}
                                placeholder="Max age (yrs, optional)"
                                className="rounded border border-slate-300 bg-white px-2.5 py-1.5"
                              />
                            </div>
                            <input
                              type="text"
                              aria-label="Reference text"
                              value={refText}
                              onChange={(e) => setRefText(e.target.value)}
                              placeholder="Display text (e.g., < 200 or 13.0 - 17.0)"
                              className="w-full rounded border border-slate-300 bg-white px-2.5 py-1.5"
                            />
                            <input
                              type="text"
                              aria-label="Source note"
                              value={sourceNote}
                              onChange={(e) => setSourceNote(e.target.value)}
                              placeholder="Source datasheet note (not a clinical threshold)"
                              className="w-full rounded border border-slate-300 bg-white px-2.5 py-1.5"
                            />
                            <button
                              type="submit"
                              disabled={isSavingInterval}
                              className="w-full rounded-md bg-teal-700 px-3 py-1.5 font-medium text-white hover:bg-teal-800 disabled:opacity-50"
                            >
                              {isSavingInterval ? "Saving Interval..." : "Save Laboratory Interval"}
                            </button>
                          </form>
                        ) : null}
                      </div>
                    )}
                  </div>
                </div>
              )}
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
