"use client";

import React, { useState, useEffect, useCallback, useRef } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { supabase } from "../lib/supabaseClient";
import {
  clearStoredGoogleAccessToken,
  consumeGoogleOAuthRedirectCallback,
  getStoredGoogleAccessToken,
  parseGoogleDriveFolderId,
  parseGoogleSpreadsheetId,
  PendingOAuthDraftState,
  startGoogleOAuthRedirect,
} from "../lib/cloudStorageAuth";
import { useFirmStore } from "../../store/useFirmStore";
import {
  Building2,
  Landmark,
  Mail,
  Image as ImageIcon,
  UploadCloud,
  Loader2,
  CheckCircle2,
  AlertCircle,
  FileSpreadsheet,
  ExternalLink,
  LogOut,
} from "lucide-react";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
const ACCENT = "#1f3864";

interface SectionHeaderProps {
  icon: React.ComponentType<{ className?: string; style?: React.CSSProperties; strokeWidth?: number; "aria-hidden"?: boolean }>;
  title: string;
  description?: string;
}

function SectionHeader({ icon: Icon, title, description }: SectionHeaderProps) {
  return (
    <div className="flex items-start gap-3 mb-5">
      <div
        className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg"
        style={{ backgroundColor: `${ACCENT}12` }}
      >
        <Icon className="h-4.5 w-4.5" style={{ color: ACCENT }} strokeWidth={2} aria-hidden={true} />
      </div>
      <div>
        <h2 className="text-[15px] font-semibold text-[#1a1a1a]">{title}</h2>
        {description && (
          <p className="text-[13px] text-[#4b5563] mt-0.5 leading-relaxed">{description}</p>
        )}
      </div>
    </div>
  );
}

interface FieldProps {
  label: string;
  name: string;
  value: string;
  onChange: (e: React.ChangeEvent<HTMLInputElement>) => void;
  placeholder: string;
  type?: string;
  helperText?: string;
  autoComplete?: string;
}

function Field({
  label,
  name,
  value,
  onChange,
  placeholder,
  type = "text",
  helperText,
  autoComplete,
}: FieldProps) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={name} className="text-[13px] font-medium text-[#374151]">
        {label}
      </label>
      <input
        id={name}
        name={name}
        type={type}
        value={value ?? ""}
        onChange={onChange}
        placeholder={placeholder}
        autoComplete={autoComplete}
        className="w-full min-h-[44px] rounded-lg border border-[#d1d5db] bg-white px-3.5 py-2.5 text-[14px] text-[#1a1a1a] placeholder:text-[#6b7280] focus:outline-none focus:ring-2 focus:ring-[#1f3864]/25 focus:border-[#1f3864] transition-shadow duration-150"
      />
      {helperText && (
        <p className="text-[12px] text-[#4b5563] leading-normal">{helperText}</p>
      )}
    </div>
  );
}

interface FirmFormState {
  firm_name: string;
  address_line1: string;
  address_line2: string;
  bank_name: string;
  account_number: string;
  ifsc_code: string;
  email_sender: string;
  logo_url: string;
  pan_number: string;
  contact_number: string;
  contact_email: string;
  bank_branch: string;
  storage_provider: string;
  workbook_id: string;
  invoices_folder_id: string;
}

export default function SettingsPage() {
  const router = useRouter();
  const { userId, firmId, isLoading: isFirmLoading, setCloudLedgerConfig } = useFirmStore();

  const [userOutboundEmail, setUserOutboundEmail] = useState("");
  const [userAppPassword, setUserAppPassword] = useState("");
  const [hasSavedAppPassword, setHasSavedAppPassword] = useState(false);

  const [form, setForm] = useState<FirmFormState>({
    firm_name: "",
    address_line1: "",
    address_line2: "",
    bank_name: "",
    account_number: "",
    ifsc_code: "",
    email_sender: "",
    logo_url: "",
    pan_number: "",
    contact_number: "",
    contact_email: "",
    bank_branch: "",
    storage_provider: "google",
    workbook_id: "",
    invoices_folder_id: "",
  });

  // Inputs allowing the firm admin to paste full Google Sheets / Drive Folder URLs or raw IDs
  const [sheetLinkInput, setSheetLinkInput] = useState("");
  const [driveFolderLinkInput, setDriveFolderLinkInput] = useState("");
  const [hasBrowserGoogleSession, setHasBrowserGoogleSession] = useState(false);

  const [loadingSettings, setLoadingSettings] = useState(true);
  const [connectingGoogle, setConnectingGoogle] = useState(false);
  const [saving, setSaving] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [showSuccess, setShowSuccess] = useState(false);
  const [googleStatusMessage, setGoogleStatusMessage] = useState("");
  const [sharingSecurityWarning, setSharingSecurityWarning] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState("");

  const pendingRedirectRef = useRef<{
    accessToken: string;
    draftState: PendingOAuthDraftState | null;
  } | null>(null);

  const runWorkspaceInitialization = useCallback(
    async (
      accessToken: string,
      sheetInputVal: string,
      folderInputVal: string,
      mergedForm: FirmFormState
    ) => {
      if (!firmId) return;
      setConnectingGoogle(true);
      setErrorMsg("");
      setGoogleStatusMessage("");

      try {
        const cleanSheetId = parseGoogleSpreadsheetId(sheetInputVal);
        const cleanFolderId = parseGoogleDriveFolderId(folderInputVal);

        const initRes = await fetch(`${API_URL}/api/firms/${firmId}/storage/init`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Storage-Token": accessToken,
          },
          body: JSON.stringify({
            provider: "google",
            existing_workbook_id: cleanSheetId || null,
            existing_invoices_folder_id: cleanFolderId || null,
            firm_name: mergedForm.firm_name || "Law Firm",
          }),
        });

        const initData = await initRes.json();
        if (!initRes.ok || initData.status !== "success") {
          throw new Error(
            initData.message ||
              initData.detail ||
              `Google workspace setup failed (HTTP ${initRes.status}).`
          );
        }

        const linkedWorkbookId: string = initData.workbook_id;
        const linkedFolderId: string =
          initData.invoices_folder_id || cleanFolderId || "";

        const updatedForm: FirmFormState = {
          ...mergedForm,
          storage_provider: "google",
          workbook_id: linkedWorkbookId,
          invoices_folder_id: linkedFolderId,
        };

        setForm(updatedForm);
        setSheetLinkInput(linkedWorkbookId);
        if (linkedFolderId) setDriveFolderLinkInput(linkedFolderId);

        // Also persist any unsaved firm form fields entered prior to OAuth redirect
        if (updatedForm.firm_name.trim()) {
          await fetch(`${API_URL}/api/firms/${firmId}/settings`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(updatedForm),
          });
        }

        setCloudLedgerConfig({
          storageProvider: "google",
          workbookId: linkedWorkbookId,
          invoicesFolderId: linkedFolderId || null,
        });

        setGoogleStatusMessage(
          `Connected "${initData.workbook_title || "Firm Ledger"}" with Clients and Transactions tabs ready.` +
            (initData.security_warning
              ? ""
              : " Access privacy verified: Restricted to invited firm members.")
        );
        setSharingSecurityWarning(initData.security_warning || null);
      } catch (err: unknown) {
        setErrorMsg(
          err instanceof Error
            ? err.message
            : "Could not initialize Google Sheets and Drive workspace."
        );
      } finally {
        setConnectingGoogle(false);
      }
    },
    [firmId, setCloudLedgerConfig]
  );

  // Consume `#access_token` hash immediately on client mount if returning from Google OAuth
  useEffect(() => {
    const callbackResult = consumeGoogleOAuthRedirectCallback();
    if (callbackResult.oauthError) {
      setErrorMsg(callbackResult.oauthError);
    }
    if (callbackResult.accessToken) {
      setHasBrowserGoogleSession(true);
      if (callbackResult.draftState?.intent === "authorize_for_agent") {
        router.replace("/agent");
        return;
      }
      pendingRedirectRef.current = {
        accessToken: callbackResult.accessToken,
        draftState: callbackResult.draftState,
      };
    } else {
      setHasBrowserGoogleSession(Boolean(getStoredGoogleAccessToken()));
    }
  }, [router]);

  useEffect(() => {
    let cancelled = false;

    async function fetchSettings() {
      if (!firmId) {
        if (!cancelled) setLoadingSettings(false);
        return;
      }

      let serverForm: Partial<FirmFormState> = {};
      try {
        const res = await fetch(`${API_URL}/api/firms/${firmId}/settings`, {
          method: "GET",
        });

        if (!res.ok) throw new Error(`Failed to load settings (${res.status})`);

        const data = await res.json();
        if (!cancelled && data && Object.keys(data).length > 0) {
          serverForm = data;
        }
      } catch {
        if (!cancelled) {
          setErrorMsg("Could not load existing firm settings. You can fill out the form below and save.");
        }
      }

      if (cancelled) return;

      // Load individual lawyer's personal outbound Gmail & App Password status
      if (userId) {
        try {
          const emailRes = await fetch(`${API_URL}/api/users/${userId}/email-config`);
          if (emailRes.ok) {
            const emailData = await emailRes.json();
            if (!cancelled) {
              setUserOutboundEmail(emailData.outbound_email || "");
              setHasSavedAppPassword(Boolean(emailData.has_app_password));
            }
          }
        } catch {
          // Non-fatal; user can still fill fields manually
        }
      }

      const pendingOAuth = pendingRedirectRef.current;
      const draftFields = (pendingOAuth?.draftState?.settingsFormDraft || {}) as Partial<FirmFormState>;

      const loadedWorkbookId =
        draftFields.workbook_id || serverForm.workbook_id || "";
      const loadedFolderId =
        draftFields.invoices_folder_id || serverForm.invoices_folder_id || "";

      const mergedForm: FirmFormState = {
        firm_name: draftFields.firm_name || serverForm.firm_name || "",
        address_line1: draftFields.address_line1 || serverForm.address_line1 || "",
        address_line2: draftFields.address_line2 || serverForm.address_line2 || "",
        bank_name: draftFields.bank_name || serverForm.bank_name || "",
        account_number: draftFields.account_number || serverForm.account_number || "",
        ifsc_code: draftFields.ifsc_code || serverForm.ifsc_code || "",
        email_sender: draftFields.email_sender || serverForm.email_sender || "",
        logo_url: draftFields.logo_url || serverForm.logo_url || "",
        pan_number: draftFields.pan_number || serverForm.pan_number || "",
        contact_number: draftFields.contact_number || serverForm.contact_number || "",
        contact_email: draftFields.contact_email || serverForm.contact_email || "",
        bank_branch: draftFields.bank_branch || serverForm.bank_branch || "",
        storage_provider: "google",
        workbook_id: loadedWorkbookId,
        invoices_folder_id: loadedFolderId,
      };

      const resolvedSheetInput =
        pendingOAuth?.draftState?.sheetLinkInput ?? loadedWorkbookId;
      const resolvedFolderInput =
        pendingOAuth?.draftState?.driveFolderLinkInput ?? loadedFolderId;

      setForm(mergedForm);
      if (resolvedSheetInput) setSheetLinkInput(resolvedSheetInput);
      if (resolvedFolderInput) setDriveFolderLinkInput(resolvedFolderInput);

      setCloudLedgerConfig({
        storageProvider: loadedWorkbookId ? "google" : null,
        workbookId: loadedWorkbookId || null,
        invoicesFolderId: loadedFolderId || null,
      });

      setLoadingSettings(false);

      // Automatically complete workspace initialization after returning from Google OAuth redirect
      if (pendingOAuth?.accessToken) {
        pendingRedirectRef.current = null;
        await runWorkspaceInitialization(
          pendingOAuth.accessToken,
          resolvedSheetInput,
          resolvedFolderInput,
          mergedForm
        );
      }
    }

    if (!isFirmLoading) {
      fetchSettings();
    }

    return () => {
      cancelled = true;
    };
  }, [firmId, userId, isFirmLoading, setCloudLedgerConfig, runWorkspaceInitialization]);

  const handleChange = useCallback((e: React.ChangeEvent<HTMLInputElement>) => {
    const { name, value } = e.target;
    setForm((prev) => ({ ...prev, [name]: value }));
  }, []);

  const handleConnectGoogleLedger = useCallback(
    async (forceAccountPicker = false) => {
      if (!firmId) {
        setErrorMsg("Your login session could not be verified. Sign in again to link Google Sheets.");
        return;
      }

      setErrorMsg("");
      setGoogleStatusMessage("");

      const existingToken = !forceAccountPicker ? getStoredGoogleAccessToken() : null;
      if (existingToken) {
        setHasBrowserGoogleSession(true);
        await runWorkspaceInitialization(
          existingToken,
          sheetLinkInput,
          driveFolderLinkInput,
          form
        );
        return;
      }

      try {
        setConnectingGoogle(true);
        startGoogleOAuthRedirect({
          intent: "init_ledger_on_settings",
          forceAccountSelection: forceAccountPicker,
          sheetLinkInput,
          driveFolderLinkInput,
          settingsFormDraft: { ...form },
        });
      } catch (err: unknown) {
        setConnectingGoogle(false);
        setErrorMsg(
          err instanceof Error
            ? err.message
            : "Could not start Google OAuth redirect."
        );
      }
    },
    [firmId, sheetLinkInput, driveFolderLinkInput, form, runWorkspaceInitialization]
  );

  const handleLogoUpload = useCallback(
    async (e: React.ChangeEvent<HTMLInputElement>) => {
      const file = e.target.files?.[0];
      if (!file || !firmId) return;

      setUploading(true);
      setErrorMsg("");

      try {
        if (form.logo_url) {
          const oldFileName = form.logo_url.split("/").pop();
          if (oldFileName) {
            await supabase.storage.from("Logos").remove([oldFileName]);
          }
        }

        const fileExt = file.name.split(".").pop();
        const fileName = `firm-${firmId}-${Date.now()}.${fileExt}`;

        const { error: uploadError } = await supabase.storage
          .from("Logos")
          .upload(fileName, file, { upsert: true });

        if (uploadError) throw uploadError;

        const { data: publicUrlData } = supabase.storage.from("Logos").getPublicUrl(fileName);
        setForm((prev) => ({ ...prev, logo_url: publicUrlData.publicUrl }));
      } catch {
        setErrorMsg("Logo upload failed. Ensure the Logos storage bucket is accessible.");
      } finally {
        setUploading(false);
      }
    },
    [form.logo_url, firmId]
  );

  const handleSave = useCallback(async () => {
    if (!firmId) {
      setErrorMsg("Authentication error. Sign in again to save firm settings.");
      return;
    }

    setSaving(true);
    setErrorMsg("");

    try {
      const normalizedWorkbookId =
        parseGoogleSpreadsheetId(sheetLinkInput) || form.workbook_id || null;
      const normalizedFolderId =
        parseGoogleDriveFolderId(driveFolderLinkInput) || form.invoices_folder_id || null;

      const payload = {
        ...form,
        storage_provider: "google",
        workbook_id: normalizedWorkbookId,
        invoices_folder_id: normalizedFolderId,
      };

      const res = await fetch(`${API_URL}/api/firms/${firmId}/settings`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });

      if (!res.ok) throw new Error(`Save failed (${res.status})`);

      // Save individual user's personal outbound Gmail & App Password
      if (userId && (userOutboundEmail.trim() || userAppPassword.trim())) {
        const emailSaveRes = await fetch(`${API_URL}/api/users/${userId}/email-config`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            outbound_email: userOutboundEmail.trim(),
            app_password: userAppPassword.trim() || null,
          }),
        });
        if (!emailSaveRes.ok) {
          throw new Error(`Personal email config save failed (${emailSaveRes.status})`);
        }
        if (userAppPassword.trim()) {
          setHasSavedAppPassword(true);
          setUserAppPassword("");
        }
      }

      setCloudLedgerConfig({
        storageProvider: normalizedWorkbookId ? "google" : null,
        workbookId: normalizedWorkbookId,
        invoicesFolderId: normalizedFolderId,
      });

      setShowSuccess(true);
      setTimeout(() => {
        router.push("/agent");
      }, 900);
    } catch {
      setErrorMsg("Could not save settings. Verify that the backend server is reachable and try again.");
    } finally {
      setSaving(false);
    }
  }, [
    form,
    sheetLinkInput,
    driveFolderLinkInput,
    firmId,
    userId,
    userOutboundEmail,
    userAppPassword,
    router,
    setCloudLedgerConfig,
  ]);

  if (isFirmLoading) {
    return (
      <div className="min-h-screen w-full flex flex-col justify-center items-center bg-[#F7F7F5] gap-3">
        <Loader2 className="h-7 w-7 animate-spin text-[#1f3864]" aria-hidden={true} />
        <p className="text-sm text-[#4b5563]">Loading firm workspace...</p>
      </div>
    );
  }

  const activeWorkbookUrl = form.workbook_id
    ? `https://docs.google.com/spreadsheets/d/${form.workbook_id}/edit`
    : null;
  const activeFolderUrl = form.invoices_folder_id
    ? `https://drive.google.com/drive/folders/${form.invoices_folder_id}`
    : null;

  return (
    <div
      className="min-h-screen w-full flex justify-center px-4 py-8 sm:py-12"
      style={{ backgroundColor: "#F7F7F5" }}
    >
      <main className="w-full max-w-3xl">
        <div className="mb-6 px-1 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <h1 className="text-[22px] font-semibold text-[#1a1a1a]">Firm Settings &amp; Ledger Storage</h1>
            <p className="text-[14px] text-[#4b5563] mt-1">
              Configure your invoice header details and connect your firm&apos;s Google Sheet and Drive folder.
            </p>
          </div>
          <div className="flex items-center gap-2.5 self-start">
            <Link
              href="/agent"
              className="inline-flex min-h-[44px] items-center justify-center rounded-lg border border-[#d1d5db] bg-white px-4 py-2 text-[13px] font-medium text-[#1f3864] hover:bg-[#f3f4f6] focus:outline-none focus:ring-2 focus:ring-[#1f3864]/25 transition-colors"
            >
              Back to Workspace
            </Link>
            <button
              type="button"
              onClick={async () => {
                clearStoredGoogleAccessToken();
                await supabase.auth.signOut();
                router.replace("/login");
              }}
              className="inline-flex min-h-[44px] items-center gap-2 rounded-lg border border-[#fecaca] bg-white px-4 py-2 text-[13px] font-medium text-[#991b1b] hover:bg-[#fef2f2] focus:outline-none focus:ring-2 focus:ring-[#991b1b]/25 transition-colors"
            >
              <LogOut className="w-4 h-4" aria-hidden={true} />
              <span>Log Out</span>
            </button>
          </div>
        </div>

        <div className="relative bg-white border border-[#e5e7eb] rounded-2xl shadow-sm overflow-hidden">
          {loadingSettings && (
            <div className="absolute inset-0 z-10 flex flex-col items-center justify-center bg-white/80 gap-2">
              <Loader2 className="h-5 w-5 animate-spin" style={{ color: ACCENT }} aria-hidden={true} />
              <span className="text-xs font-medium text-[#4b5563]">Loading saved settings...</span>
            </div>
          )}

          <div className="p-6 sm:p-8 space-y-9">
            {/* Section 1: Firm-Owned Cloud Ledger (Google Sheets & Drive) */}
            <section aria-labelledby="cloud-storage-heading">
              <SectionHeader
                icon={FileSpreadsheet}
                title="Client & Financial Storage (Google Sheets & Drive)"
                description="Client records, earnings, expenses, and invoice PDFs stay exclusively inside your own Google Workspace. No financial rows or OAuth tokens are stored in our database."
              />

              <div className="rounded-xl border border-[#e5e7eb] bg-[#F7F7F5] p-4 sm:p-5 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-[13px] font-medium text-[#1a1a1a]">
                    Status:{" "}
                    {form.workbook_id ? (
                      <span className="text-[#166534] font-semibold">
                        Google Sheet linked ({hasBrowserGoogleSession ? "browser session active" : "reconnect session required"})
                      </span>
                    ) : (
                      <span className="text-[#92400e] font-semibold">
                        Not linked yet
                      </span>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-3">
                    {activeWorkbookUrl && (
                      <a
                        href={activeWorkbookUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1.5 text-[13px] font-medium text-[#1f3864] underline underline-offset-4 hover:text-[#162b50]"
                      >
                        <ExternalLink className="h-3.5 w-3.5" aria-hidden={true} />
                        Open Linked Google Sheet
                      </a>
                    )}
                    {activeFolderUrl && (
                      <a
                        href={activeFolderUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1.5 text-[13px] font-medium text-[#1f3864] underline underline-offset-4 hover:text-[#162b50]"
                      >
                        <ExternalLink className="h-3.5 w-3.5" aria-hidden={true} />
                        Open Invoices Folder
                      </a>
                    )}
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-4">
                  <Field
                    label="Google Sheet URL or Spreadsheet ID (optional)"
                    name="google_sheet_link"
                    value={sheetLinkInput}
                    onChange={(e) => setSheetLinkInput(e.target.value)}
                    placeholder="https://docs.google.com/spreadsheets/d/your-sheet-id/edit"
                    helperText="Paste an existing Google Sheet link to use it, or leave empty to create a new ledger sheet in your Drive."
                  />
                  <Field
                    label="Google Drive Invoices Folder URL or Folder ID (optional)"
                    name="google_drive_folder_link"
                    value={driveFolderLinkInput}
                    onChange={(e) => setDriveFolderLinkInput(e.target.value)}
                    placeholder="https://drive.google.com/drive/folders/your-folder-id"
                    helperText="Generated PDFs are organized under Firm Name - Invoices / Lawyer Name / Client Name inside this folder."
                  />
                </div>

                <div className="flex flex-wrap items-center gap-3 pt-1">
                  <button
                    type="button"
                    onClick={() => handleConnectGoogleLedger(false)}
                    disabled={connectingGoogle || loadingSettings}
                    className="inline-flex min-h-[44px] items-center justify-center gap-2 rounded-lg bg-[#1f3864] px-4 py-2.5 text-[13px] font-medium text-white hover:bg-[#162b50] focus:outline-none focus:ring-2 focus:ring-[#1f3864]/30 focus:ring-offset-2 disabled:opacity-60 transition-colors"
                  >
                    {connectingGoogle && <Loader2 className="h-4 w-4 animate-spin" aria-hidden={true} />}
                    {connectingGoogle
                      ? "Connecting to Google..."
                      : form.workbook_id
                      ? "Verify & Sync Google Workspace"
                      : "Connect Google Account & Initialize Ledger"}
                  </button>

                  {hasBrowserGoogleSession && (
                    <button
                      type="button"
                      onClick={() => handleConnectGoogleLedger(true)}
                      disabled={connectingGoogle || loadingSettings}
                      className="inline-flex min-h-[44px] items-center justify-center rounded-lg border border-[#d1d5db] bg-white px-4 py-2.5 text-[13px] font-medium text-[#374151] hover:bg-[#f3f4f6] focus:outline-none focus:ring-2 focus:ring-[#1f3864]/25 disabled:opacity-60 transition-colors"
                    >
                      Switch Google Account
                    </button>
                  )}
                </div>

                {googleStatusMessage && (
                  <div className="flex items-start gap-2 rounded-lg border border-[#bbf7d0] bg-[#f0fdf4] px-3.5 py-2.5 text-[13px] text-[#166534]">
                    <CheckCircle2 className="h-4 w-4 mt-0.5 shrink-0" aria-hidden={true} />
                    <span>{googleStatusMessage}</span>
                  </div>
                )}

                {sharingSecurityWarning && (
                  <div
                    role="alert"
                    className="flex items-start gap-2 rounded-lg border border-[#fecaca] bg-[#fef2f2] px-3.5 py-2.5 text-[13px] text-[#991b1b]"
                  >
                    <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" aria-hidden={true} />
                    <span>{sharingSecurityWarning}</span>
                  </div>
                )}
              </div>
            </section>

            <div className="border-t border-[#e5e7eb]" />

            {/* Section 2: Firm Details */}
            <section>
              <SectionHeader
                icon={Building2}
                title="Firm Details"
                description="Registered name, address, and tax identifier printed on generated invoices."
              />
              <div className="grid grid-cols-1 gap-4">
                <Field
                  label="Firm Name"
                  name="firm_name"
                  value={form.firm_name}
                  onChange={handleChange}
                  placeholder="Registered firm name"
                />
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <Field
                    label="Address Line 1"
                    name="address_line1"
                    value={form.address_line1}
                    onChange={handleChange}
                    placeholder="Street address, floor, building"
                  />
                  <Field
                    label="Address Line 2"
                    name="address_line2"
                    value={form.address_line2}
                    onChange={handleChange}
                    placeholder="City, state, PIN code"
                  />
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <Field
                    label="Contact Email"
                    name="contact_email"
                    type="email"
                    value={form.contact_email}
                    onChange={handleChange}
                    placeholder="contact@yourfirm.com"
                  />
                  <Field
                    label="Contact Number"
                    name="contact_number"
                    value={form.contact_number}
                    onChange={handleChange}
                    placeholder="+91 00000 00000"
                  />
                </div>
                <Field
                  label="PAN Number"
                  name="pan_number"
                  value={form.pan_number}
                  onChange={handleChange}
                  placeholder="10-character PAN"
                />
              </div>
            </section>

            <div className="border-t border-[#e5e7eb]" />

            {/* Section 3: Banking Information */}
            <section>
              <SectionHeader
                icon={Landmark}
                title="Banking Information"
                description="Payment account details displayed at the bottom of client invoices."
              />
              <div className="grid grid-cols-1 gap-4">
                <Field
                  label="Bank Name"
                  name="bank_name"
                  value={form.bank_name}
                  onChange={handleChange}
                  placeholder="Bank name"
                />
                <Field
                  label="Bank Branch Location"
                  name="bank_branch"
                  value={form.bank_branch}
                  onChange={handleChange}
                  placeholder="Branch name and city"
                />
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <Field
                    label="Account Number"
                    name="account_number"
                    value={form.account_number}
                    onChange={handleChange}
                    placeholder="Current account number"
                  />
                  <Field
                    label="IFSC Code"
                    name="ifsc_code"
                    value={form.ifsc_code}
                    onChange={handleChange}
                    placeholder="11-character IFSC code"
                  />
                </div>
              </div>
            </section>

            <div className="border-t border-[#e5e7eb]" />

            {/* Section 4: Per-User Outbound Gmail SMTP */}
            <section>
              <SectionHeader
                icon={Mail}
                title="My Outbound Email (Per-User Gmail SMTP)"
                description="Each lawyer configures their own Gmail address and 16-character Google App Password so invoices and receipts send from your personal account."
              />
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <Field
                  label="My Outbound Gmail Address"
                  name="user_outbound_email"
                  type="email"
                  value={userOutboundEmail}
                  onChange={(e) => setUserOutboundEmail(e.target.value)}
                  placeholder="yourname@gmail.com"
                  autoComplete="off"
                />
                <Field
                  label="My Gmail App Password"
                  name="user_app_password"
                  type="password"
                  value={userAppPassword}
                  onChange={(e) => setUserAppPassword(e.target.value)}
                  autoComplete="new-password"
                  placeholder={
                    hasSavedAppPassword
                      ? "Saved (leave blank to keep current)"
                      : "16-character Google App Password"
                  }
                  helperText={
                    hasSavedAppPassword
                      ? "Your App Password is saved. Enter a new one only if you want to rotate it."
                      : "Generate under Google Account > Security > 2-Step Verification > App passwords."
                  }
                />
              </div>
            </section>

            <div className="border-t border-[#e5e7eb]" />

            {/* Section 5: Logo Upload */}
            <section>
              <SectionHeader
                icon={ImageIcon}
                title="Firm Logo"
                description="Displayed at the top of every generated PDF invoice."
              />
              <div className="flex items-center gap-4">
                <div className="flex h-16 w-16 shrink-0 items-center justify-center rounded-lg border border-dashed border-[#d1d5db] bg-[#F7F7F5] overflow-hidden">
                  {form.logo_url ? (
                    <img
                      src={form.logo_url}
                      alt="Uploaded firm logo"
                      width={64}
                      height={64}
                      className="h-full w-full object-contain"
                    />
                  ) : (
                    <ImageIcon className="h-5 w-5 text-[#6b7280]" aria-hidden={true} />
                  )}
                </div>

                <label
                  htmlFor="logo-upload"
                  className="inline-flex min-h-[44px] items-center gap-2 rounded-lg border border-[#d1d5db] bg-white px-4 py-2.5 text-[13px] font-medium text-[#374151] transition-colors hover:bg-[#F7F7F5] focus-within:ring-2 focus-within:ring-[#1f3864]/25"
                >
                  {uploading ? (
                    <Loader2 className="h-4 w-4 animate-spin" style={{ color: ACCENT }} aria-hidden={true} />
                  ) : (
                    <UploadCloud className="h-4 w-4" style={{ color: ACCENT }} aria-hidden={true} />
                  )}
                  {uploading ? "Uploading..." : form.logo_url ? "Replace Logo" : "Upload Logo"}
                  <input
                    id="logo-upload"
                    type="file"
                    accept="image/*"
                    className="sr-only"
                    onChange={handleLogoUpload}
                    disabled={uploading}
                  />
                </label>
              </div>
            </section>
          </div>

          {/* Footer / Save bar */}
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-t border-[#e5e7eb] bg-[#F7F7F5] px-6 sm:px-8 py-4">
            <div className="min-h-[20px] flex items-center gap-2">
              {errorMsg && (
                <div role="alert" className="flex items-start gap-1.5 text-[13px] text-[#b91c1c]">
                  <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" aria-hidden={true} />
                  <span>{errorMsg}</span>
                </div>
              )}
              {showSuccess && !errorMsg && (
                <div role="status" className="flex items-center gap-1.5 text-[13px] text-[#166534]">
                  <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden={true} />
                  <span>Settings saved. Opening billing workspace...</span>
                </div>
              )}
            </div>

            <button
              type="button"
              onClick={handleSave}
              disabled={saving || uploading || loadingSettings}
              className="inline-flex min-h-[44px] items-center justify-center gap-2 rounded-lg px-5 py-2.5 text-[13px] font-medium text-white hover:bg-[#162b50] focus:outline-none focus:ring-2 focus:ring-[#1f3864]/30 focus:ring-offset-2 disabled:opacity-60 transition-colors"
              style={{ backgroundColor: ACCENT }}
            >
              {saving && <Loader2 className="h-4 w-4 animate-spin" aria-hidden={true} />}
              {saving ? "Saving..." : "Save Firm Settings"}
            </button>
          </div>
        </div>
      </main>
    </div>
  );
}
