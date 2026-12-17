"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Loader2,
  MailPlus,
  Save,
  ShieldCheck,
  UserCheck,
} from "lucide-react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import {
  ApiRequestError,
  fetchMyPatientProfile,
  updateMyPatientProfile,
} from "@/lib/api";
import type { PatientProfile } from "@/types/labsense";

const BLOOD_GROUPS = ["", "A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"] as const;
const PHONE_REGEX = /^\+?[1-9]\d{6,14}$/;
const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

interface ProfileFormState {
  full_name: string;
  date_of_birth: string;
  gender: string;
  phone_number: string;
  email: string;
  blood_group: string;
  address: string;
  city: string;
  state: string;
  postal_code: string;
  country: string;
  emergency_contact_name: string;
  emergency_contact_phone: string;
}

function toFormState(profile: PatientProfile): ProfileFormState {
  return {
    full_name: profile.full_name ?? "",
    date_of_birth: profile.date_of_birth ?? "",
    gender: profile.gender ?? "",
    phone_number: profile.phone_number ?? "",
    email: profile.email ?? "",
    blood_group: profile.blood_group ?? "",
    address: profile.address ?? "",
    city: profile.city ?? "",
    state: profile.state ?? "",
    postal_code: profile.postal_code ?? "",
    country: profile.country ?? "",
    emergency_contact_name: profile.emergency_contact_name ?? "",
    emergency_contact_phone: profile.emergency_contact_phone ?? "",
  };
}

function cleanPhone(raw: string): string {
  return raw.trim().replace(/[\s\-().]+/g, "");
}

export default function PatientProfilePage() {
  const { user, isLoading: authLoading } = useTenantContext();
  const [profile, setProfile] = useState<PatientProfile | null>(null);
  const [form, setForm] = useState<ProfileFormState>({
    full_name: "",
    date_of_birth: "",
    gender: "",
    phone_number: "",
    email: "",
    blood_group: "",
    address: "",
    city: "",
    state: "",
    postal_code: "",
    country: "",
    emergency_contact_name: "",
    emergency_contact_phone: "",
  });
  const [isLoadingProfile, setIsLoadingProfile] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});

  useEffect(() => {
    if (authLoading) {
      return;
    }
    if (!user) {
      let active = true;
      Promise.resolve().then(() => {
        if (!active) return;
        setProfile(null);
      });
      return () => {
        active = false;
      };
    }

    const controller = new AbortController();
    async function loadProfile() {
      setIsLoadingProfile(true);
      setErrorMessage(null);
      try {
        const loaded = await fetchMyPatientProfile(controller.signal);
        setProfile(loaded);
        setForm(toFormState(loaded));
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setProfile(null);
        setErrorMessage(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to load your patient profile.",
        );
      } finally {
        setIsLoadingProfile(false);
      }
    }

    void loadProfile();
    return () => controller.abort();
  }, [authLoading, user]);

  const validateForm = (): boolean => {
    const errors: Record<string, string> = {};
    if (form.full_name.trim().length < 2) {
      errors.full_name = "Full name must contain at least 2 characters.";
    }
    if (form.email.trim() && !EMAIL_REGEX.test(form.email.trim())) {
      errors.email = "Enter a valid email address.";
    }
    if (form.phone_number.trim() && !PHONE_REGEX.test(cleanPhone(form.phone_number))) {
      errors.phone_number = "Phone number must contain 7 to 15 digits (optional '+' prefix).";
    }
    if (
      form.emergency_contact_phone.trim() &&
      !PHONE_REGEX.test(cleanPhone(form.emergency_contact_phone))
    ) {
      errors.emergency_contact_phone =
        "Emergency phone must contain 7 to 15 digits (optional '+' prefix).";
    }
    if (form.date_of_birth) {
      const today = new Date().toISOString().slice(0, 10);
      if (form.date_of_birth > today) {
        errors.date_of_birth = "Date of birth cannot be in the future.";
      }
    }

    setFieldErrors(errors);
    return Object.keys(errors).length === 0;
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);
    if (!validateForm()) {
      return;
    }

    setIsSaving(true);
    try {
      const updated = await updateMyPatientProfile({
        full_name: form.full_name.trim(),
        date_of_birth: form.date_of_birth || null,
        gender: form.gender.trim() || null,
        phone_number: form.phone_number.trim() ? cleanPhone(form.phone_number) : null,
        email: form.email.trim().toLowerCase() || null,
        blood_group: form.blood_group || null,
        address: form.address.trim() || null,
        city: form.city.trim() || null,
        state: form.state.trim() || null,
        postal_code: form.postal_code.trim() || null,
        country: form.country.trim() || null,
        emergency_contact_name: form.emergency_contact_name.trim() || null,
        emergency_contact_phone: form.emergency_contact_phone.trim()
          ? cleanPhone(form.emergency_contact_phone)
          : null,
      });
      setProfile(updated);
      setForm(toFormState(updated));
      setStatusMessage("Patient profile updated securely.");
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Unable to save profile updates.",
      );
    } finally {
      setIsSaving(false);
    }
  };

  if (authLoading || isLoadingProfile) {
    return (
      <Card className="flex items-center justify-center gap-2 p-8 text-sm text-slate-600">
        <Loader2 className="h-4 w-4 animate-spin text-blue-600" aria-hidden="true" />
        <span>Loading patient profile...</span>
      </Card>
    );
  }

  if (!user) {
    return (
      <Card className="p-6 sm:p-8">
        <div className="mx-auto max-w-md space-y-4 text-center">
          <UserCheck className="mx-auto h-10 w-10 text-blue-600" aria-hidden="true" />
          <h2 className="text-lg font-semibold text-slate-900">Sign in to view your profile</h2>
          <p className="text-sm text-slate-600">
            Patient demographic and contact information is protected. Sign in with your patient
            account to manage your profile or accept organization invitations.
          </p>
          <Link
            href="/login"
            className="inline-flex items-center justify-center rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
          >
            Go to Sign In
          </Link>
        </div>
      </Card>
    );
  }

  return (
    <div className="space-y-6">
      {errorMessage && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-700" aria-hidden="true" />
          <span>{errorMessage}</span>
        </div>
      )}

      {statusMessage && (
        <div
          role="status"
          className="flex items-start gap-2.5 rounded-lg border border-teal-200 bg-teal-50 p-3 text-xs text-teal-900"
        >
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-teal-700" aria-hidden="true" />
          <span>{statusMessage}</span>
        </div>
      )}

      {profile && (
        <div className="grid gap-6 lg:grid-cols-3">
          <Card className="p-5 lg:col-span-1">
            <div className="flex items-center justify-between border-b border-slate-100 pb-4">
              <div className="flex items-center gap-2.5">
                <UserCheck className="h-5 w-5 text-blue-600" aria-hidden="true" />
                <div>
                  <h2 className="text-base font-semibold text-slate-900">Account Overview</h2>
                  <p className="text-xs text-slate-500">Patient identity &amp; privacy</p>
                </div>
              </div>
              {profile.is_synthetic && <Badge variant="neutral">Synthetic</Badge>}
            </div>

            <dl className="mt-4 space-y-3 text-xs">
              <div className="flex items-center justify-between gap-2">
                <dt className="text-slate-500">Account Name</dt>
                <dd className="font-medium text-slate-900">{profile.full_name}</dd>
              </div>
              <div className="flex items-center justify-between gap-2">
                <dt className="text-slate-500">Account Email</dt>
                <dd className="font-medium text-slate-900">{user.email}</dd>
              </div>
              <div className="flex items-center justify-between gap-2">
                <dt className="text-slate-500">Patient Reference</dt>
                <dd className="font-mono text-slate-800">{profile.mrn}</dd>
              </div>
              <div className="flex items-center justify-between gap-2">
                <dt className="text-slate-500">Profile Created</dt>
                <dd className="text-slate-700">{profile.created_at.slice(0, 10)}</dd>
              </div>
              <div className="flex items-center justify-between gap-2">
                <dt className="text-slate-500">Last Updated</dt>
                <dd className="text-slate-700">{profile.updated_at.slice(0, 10)}</dd>
              </div>
            </dl>

            <div className="mt-5 rounded-lg border border-teal-200 bg-teal-50/70 p-3 text-xs text-teal-900">
              <div className="flex items-start gap-2">
                <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-teal-700" aria-hidden="true" />
                <p>
                  Organizations can only view your profile after you accept an invitation and
                  explicitly grant consent.
                </p>
              </div>
            </div>

            <div className="mt-4">
              <Link
                href="/invitations/accept"
                className="flex w-full items-center justify-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                <MailPlus className="h-4 w-4 text-blue-600" aria-hidden="true" />
                Accept an Organization Invitation
              </Link>
            </div>
          </Card>

          <Card className="p-5 sm:p-6 lg:col-span-2">
            <div className="border-b border-slate-100 pb-4">
              <h2 className="text-base font-semibold text-slate-900">
                Demographic &amp; Contact Information
              </h2>
              <p className="text-xs text-slate-500">
                All optional fields may remain blank. No government ID numbers are collected.
              </p>
            </div>

            <form onSubmit={handleSubmit} noValidate className="mt-5 space-y-5">
              <div className="grid gap-4 sm:grid-cols-2">
                <div className="sm:col-span-2">
                  <label htmlFor="full-name" className="block text-xs font-medium text-slate-700">
                    Full Name
                  </label>
                  <input
                    id="full-name"
                    type="text"
                    value={form.full_name}
                    onChange={(e) => setForm({ ...form, full_name: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                  {fieldErrors.full_name && (
                    <p className="mt-1 text-xs text-rose-600">{fieldErrors.full_name}</p>
                  )}
                </div>

                <div>
                  <label htmlFor="dob" className="block text-xs font-medium text-slate-700">
                    Date of Birth
                  </label>
                  <input
                    id="dob"
                    type="date"
                    value={form.date_of_birth}
                    onChange={(e) => setForm({ ...form, date_of_birth: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                  {fieldErrors.date_of_birth && (
                    <p className="mt-1 text-xs text-rose-600">{fieldErrors.date_of_birth}</p>
                  )}
                </div>

                <div>
                  <label htmlFor="gender" className="block text-xs font-medium text-slate-700">
                    Gender (Optional)
                  </label>
                  <input
                    id="gender"
                    type="text"
                    value={form.gender}
                    onChange={(e) => setForm({ ...form, gender: e.target.value })}
                    placeholder="e.g., Female, Male, Non-binary"
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                </div>

                <div>
                  <label htmlFor="phone" className="block text-xs font-medium text-slate-700">
                    Phone Number
                  </label>
                  <input
                    id="phone"
                    type="tel"
                    value={form.phone_number}
                    onChange={(e) => setForm({ ...form, phone_number: e.target.value })}
                    placeholder="+919800000001"
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                  {fieldErrors.phone_number && (
                    <p className="mt-1 text-xs text-rose-600">{fieldErrors.phone_number}</p>
                  )}
                </div>

                <div>
                  <label htmlFor="profile-email" className="block text-xs font-medium text-slate-700">
                    Contact Email
                  </label>
                  <input
                    id="profile-email"
                    type="email"
                    value={form.email}
                    onChange={(e) => setForm({ ...form, email: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                  {fieldErrors.email && (
                    <p className="mt-1 text-xs text-rose-600">{fieldErrors.email}</p>
                  )}
                </div>

                <div>
                  <label htmlFor="blood-group" className="block text-xs font-medium text-slate-700">
                    Blood Group (Optional)
                  </label>
                  <select
                    id="blood-group"
                    value={form.blood_group}
                    onChange={(e) => setForm({ ...form, blood_group: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  >
                    <option value="">Not specified</option>
                    {BLOOD_GROUPS.filter(Boolean).map((bg) => (
                      <option key={bg} value={bg}>
                        {bg}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label htmlFor="country" className="block text-xs font-medium text-slate-700">
                    Country
                  </label>
                  <input
                    id="country"
                    type="text"
                    value={form.country}
                    onChange={(e) => setForm({ ...form, country: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                </div>

                <div className="sm:col-span-2">
                  <label htmlFor="address" className="block text-xs font-medium text-slate-700">
                    Street Address
                  </label>
                  <input
                    id="address"
                    type="text"
                    value={form.address}
                    onChange={(e) => setForm({ ...form, address: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                </div>

                <div>
                  <label htmlFor="city" className="block text-xs font-medium text-slate-700">
                    City
                  </label>
                  <input
                    id="city"
                    type="text"
                    value={form.city}
                    onChange={(e) => setForm({ ...form, city: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                </div>

                <div>
                  <label htmlFor="state" className="block text-xs font-medium text-slate-700">
                    State / Province
                  </label>
                  <input
                    id="state"
                    type="text"
                    value={form.state}
                    onChange={(e) => setForm({ ...form, state: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                </div>

                <div>
                  <label htmlFor="postal-code" className="block text-xs font-medium text-slate-700">
                    Postal Code
                  </label>
                  <input
                    id="postal-code"
                    type="text"
                    value={form.postal_code}
                    onChange={(e) => setForm({ ...form, postal_code: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                </div>

                <div>
                  <label htmlFor="emergency-name" className="block text-xs font-medium text-slate-700">
                    Emergency Contact Name (Optional)
                  </label>
                  <input
                    id="emergency-name"
                    type="text"
                    value={form.emergency_contact_name}
                    onChange={(e) => setForm({ ...form, emergency_contact_name: e.target.value })}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                </div>

                <div className="sm:col-span-2">
                  <label htmlFor="emergency-phone" className="block text-xs font-medium text-slate-700">
                    Emergency Contact Phone (Optional)
                  </label>
                  <input
                    id="emergency-phone"
                    type="tel"
                    value={form.emergency_contact_phone}
                    onChange={(e) => setForm({ ...form, emergency_contact_phone: e.target.value })}
                    placeholder="+919800000002"
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                  {fieldErrors.emergency_contact_phone && (
                    <p className="mt-1 text-xs text-rose-600">
                      {fieldErrors.emergency_contact_phone}
                    </p>
                  )}
                </div>
              </div>

              <div className="flex justify-end border-t border-slate-100 pt-4">
                <button
                  type="submit"
                  disabled={isSaving}
                  className="inline-flex items-center gap-2 rounded-lg bg-blue-600 px-4 py-2.5 text-sm font-medium text-white hover:bg-blue-700 disabled:cursor-not-allowed disabled:bg-blue-400"
                >
                  {isSaving ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                      Saving...
                    </>
                  ) : (
                    <>
                      <Save className="h-4 w-4" aria-hidden="true" />
                      Save Profile
                    </>
                  )}
                </button>
              </div>
            </form>
          </Card>
        </div>
      )}
    </div>
  );
}
