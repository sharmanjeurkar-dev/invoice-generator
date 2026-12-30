"use client";

import React, { useState, useRef, useEffect, useCallback } from "react";
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ResponsiveContainer,
  PieChart,
  Pie,
  Cell,
  LineChart,
  Line,
} from "recharts";
import html2canvas from "html2canvas";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useFirmStore } from "../../store/useFirmStore";
import {
  clearStoredGoogleAccessToken,
  getStoredGoogleAccessToken,
  startGoogleOAuthRedirect,
} from "../lib/cloudStorageAuth";
import {
  Scale,
  Send,
  Loader2,
  AlertCircle,
  CheckCircle2,
  FileDown,
  Settings,
  User,
  ExternalLink,
  FileSpreadsheet,
  LogOut,
  Users,
} from "lucide-react";
import { supabase } from "../lib/supabaseClient";

type Role = "user" | "ai";

const CHART_COLORS = ["#1f3864", "#0f766e", "#b45309", "#991b1b"];

interface ClientFieldDiff {
  field: string;
  old: string;
  new: string;
}

interface PendingClientSavePayload {
  is_new_client: boolean;
  name: string;
  address_line1: string;
  address_line2: string;
  address_line3: string;
  email: string | null;
  changes?: ClientFieldDiff[];
}

interface ChartConfig {
  chart_type: "bar" | "line" | "pie";
  title: string;
  x_key?: string;
  data_keys?: string[];
  data: Record<string, string | number>[];
}

interface Message {
  id: string;
  role: Role;
  text: string;
  fileUrl?: string;
  fileName?: string;
  driveUrl?: string;
  pendingClient?: PendingClientSavePayload;
  clientSaveState?: "pending" | "saved" | "dismissed";
  dashboardData?: ChartConfig[];
}

type Status = "idle" | "thinking" | "rendering" | "success" | "error";

function buildPromptPayload(
  messages: Message[],
  latestUserText: string,
  sessionId: string
): string {
  const safeId = sessionId || "PENDING-ID";
  const systemNote = `\n\n[SYSTEM NOTE: IF you are drafting an invoice, the invoice_number for this session is ${safeId}. Ignore this ID if the user is logging an expense or asking for a report.]`;

  if (messages.length === 0) return latestUserText + systemNote;

  // Only carry conversation history from the current in-progress task.
  // Once an invoice PDF or analytics dashboard completes, the next user
  // message starts fresh instead of re-triggering the old draft_invoice prompt.
  let activeStartIndex = 0;
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i].role === "ai" && (messages[i].fileUrl || messages[i].dashboardData)) {
      activeStartIndex = i + 1;
      break;
    }
  }
  const activeMessages = messages.slice(activeStartIndex);
  if (activeMessages.length === 0) return latestUserText + systemNote;

  const history = activeMessages
    .map((m) => (m.role === "user" ? `User: ${m.text}` : `AI asked: ${m.text}`))
    .join("\n");

  return history + `\nUser answered: ${latestUserText}` + systemNote;
}

function uid(): string {
  return Math.random().toString(36).slice(2, 9);
}

function formatYAxisValue(value: number): string {
  if (value >= 1000) return `₹${value / 1000}k`;
  return `₹${value}`;
}

function decodeBase64Json<T>(encodedValue: string | null): T | undefined {
  if (!encodedValue) return undefined;
  try {
    const decoded = window.atob(encodedValue);
    return JSON.parse(decoded) as T;
  } catch {
    return undefined;
  }
}

function DashboardHeader() {
  const router = useRouter();
  const [userName, setUserName] = useState("User");
  const [isAdmin, setIsAdmin] = useState(false);
  const [pendingCount, setPendingCount] = useState(0);
  const [loggingOut, setLoggingOut] = useState(false);

  const handleLogout = async () => {
    setLoggingOut(true);
    try {
      clearStoredGoogleAccessToken();
      await supabase.auth.signOut();
    } finally {
      router.replace("/login");
    }
  };

  useEffect(() => {
    const fetchUserProfile = async () => {
      const {
        data: { user },
        error: authError,
      } = await supabase.auth.getUser();
      if (authError || !user) return;

      const { data } = await supabase
        .from("profiles")
        .select("full_name, role, firm_id")
        .eq("id", user.id)
        .single();

      if (data?.full_name) {
        setUserName(data.full_name);
      } else {
        setUserName(user.email?.split("@")[0] || "User");
      }

      if (data?.role === "admin" && data?.firm_id) {
        setIsAdmin(true);
        try {
          const apiUrl = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
          const res = await fetch(`${apiUrl}/api/firms/${data.firm_id}/team`);
          if (res.ok) {
            const members: Array<{ status?: string }> = await res.json();
            const unapproved = members.filter((m) => m.status !== "approved").length;
            setPendingCount(unapproved);
          }
        } catch {
          // Non-fatal: badge simply stays at 0 if backend is unreachable
        }
      }
    };

    fetchUserProfile();
  }, []);

  return (
    <header className="flex justify-between items-center px-5 py-3.5 bg-white border-b border-[#e5e7eb]">
      <div className="flex items-center gap-2 font-semibold text-[#1f3864] tracking-wider uppercase text-sm">
        <Scale className="w-4 h-4 text-[#1f3864]" aria-hidden={true} />
        <span>Ledger</span>
      </div>

      <div className="flex items-center gap-3">
        {isAdmin && (
          <Link
            href="/team"
            className="inline-flex min-h-[44px] items-center gap-2 text-sm font-medium text-[#374151] hover:text-[#1f3864] bg-[#F7F7F5] hover:bg-[#ededeb] border border-[#d1d5db] px-3.5 py-2 rounded-lg transition-colors focus:outline-none focus:ring-2 focus:ring-[#1f3864]/25"
          >
            <Users className="w-4 h-4" aria-hidden={true} />
            <span>
              Team
              {pendingCount > 0 && (
                <sup
                  className="ml-1 inline-flex items-center justify-center rounded-full bg-[#b91c1c] px-1.5 py-0.5 text-[10px] font-bold leading-none text-white"
                  title={`${pendingCount} unapproved employee${pendingCount === 1 ? "" : "s"}`}
                >
                  {pendingCount}
                </sup>
              )}
            </span>
          </Link>
        )}
        <Link
          href="/settings"
          className="inline-flex min-h-[44px] items-center gap-2 text-sm font-medium text-[#374151] hover:text-[#1f3864] bg-[#F7F7F5] hover:bg-[#ededeb] border border-[#d1d5db] px-3.5 py-2 rounded-lg transition-colors focus:outline-none focus:ring-2 focus:ring-[#1f3864]/25"
        >
          <Settings className="w-4 h-4" aria-hidden={true} />
          <span>Firm Settings</span>
        </Link>
        <div className="flex items-center gap-2 pl-1">
          <div className="w-8 h-8 rounded-full bg-[#1f3864]/10 flex items-center justify-center">
            <User className="w-4 h-4 text-[#1f3864]" aria-hidden={true} />
          </div>
          <span className="text-sm font-medium text-[#1a1a1a] hidden sm:inline">{userName}</span>
        </div>
        <button
          type="button"
          onClick={handleLogout}
          disabled={loggingOut}
          className="inline-flex min-h-[44px] items-center gap-2 text-sm font-medium text-[#991b1b] hover:text-[#7f1d1d] bg-white hover:bg-[#fef2f2] border border-[#fecaca] px-3.5 py-2 rounded-lg transition-colors focus:outline-none focus:ring-2 focus:ring-[#991b1b]/25 disabled:opacity-60"
        >
          <LogOut className="w-4 h-4" aria-hidden={true} />
          <span>{loggingOut ? "Signing out..." : "Log Out"}</span>
        </button>
      </div>
    </header>
  );
}

interface PendingClientSaveCardProps {
  firmId: string;
  apiUrl: string;
  initialClient: PendingClientSavePayload;
  saveState: "pending" | "saved" | "dismissed";
  onMarkedSaved: () => void;
  onDismiss: () => void;
  onAuthExpired: () => void;
}

function PendingClientSaveCard({
  firmId,
  apiUrl,
  initialClient,
  saveState,
  onMarkedSaved,
  onDismiss,
  onAuthExpired,
}: PendingClientSaveCardProps) {
  const [isEditing, setIsEditing] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [cardError, setCardError] = useState("");
  const [draft, setDraft] = useState({
    name: initialClient.name,
    address_line1: initialClient.address_line1,
    address_line2: initialClient.address_line2 || "",
    address_line3: initialClient.address_line3 || "",
    email: initialClient.email || "",
  });

  if (saveState === "dismissed") return null;

  if (saveState === "saved") {
    return (
      <div className="mt-4 rounded-xl border border-[#bbf7d0] bg-[#f0fdf4] px-4 py-3 text-xs font-medium text-[#166534] flex items-center gap-2">
        <CheckCircle2 className="w-4 h-4 shrink-0" aria-hidden={true} />
        <span>Saved {draft.name} to your Clients Google Sheet.</span>
      </div>
    );
  }

  const handleConfirmSave = async () => {
    setIsSaving(true);
    setCardError("");
    try {
      const token = getStoredGoogleAccessToken();
      if (!token) {
        onAuthExpired();
        throw new Error(
          "Your Google session expired. Click Authorize Google Session at the top of the page, then click Save Client."
        );
      }

      const res = await fetch(`${apiUrl}/api/firms/${firmId}/clients/save`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Storage-Provider": "google",
          "X-Storage-Token": token,
        },
        body: JSON.stringify({
          name: draft.name.trim(),
          address_line1: draft.address_line1.trim(),
          address_line2: draft.address_line2.trim(),
          address_line3: draft.address_line3.trim(),
          email: draft.email.trim() || null,
          overwrite_existing: !initialClient.is_new_client,
        }),
      });

      const body = await res.json();
      if (res.status === 401) {
        clearStoredGoogleAccessToken();
        onAuthExpired();
        throw new Error("Google session expired. Click Authorize Google Session above and retry.");
      }
      if (!res.ok || body.status !== "success") {
        throw new Error(body.message || body.detail || "Could not save client to Google Sheets.");
      }
      onMarkedSaved();
    } catch (err: unknown) {
      setCardError(err instanceof Error ? err.message : "Failed to save client details.");
    } finally {
      setIsSaving(false);
    }
  };

  const formattedAddress = [draft.address_line1, draft.address_line2, draft.address_line3]
    .map((s) => s.trim())
    .filter(Boolean)
    .join(", ");

  return (
    <div className="mt-4 rounded-xl border border-[#d1d5db] bg-white p-4 text-left space-y-3">
      <div>
        <p className="text-xs font-semibold text-[#1f3864]">
          {initialClient.is_new_client
            ? "New client inferred from conversation"
            : "Updated client details inferred from conversation"}
        </p>
        <p className="text-xs text-[#4b5563] mt-0.5">
          Confirm whether to save these details to your firm&apos;s Clients tab in Google Sheets:
        </p>
      </div>

      {!isEditing ? (
        <div className="space-y-2">
          {!initialClient.is_new_client && initialClient.changes && initialClient.changes.length > 0 && (
            <div className="rounded-lg border border-[#e5e7eb] bg-[#fafafa] px-3.5 py-2.5 text-xs space-y-1.5">
              <p className="font-semibold text-[#374151]">Detected changes:</p>
              {initialClient.changes.map((diff) => (
                <div key={diff.field} className="space-y-0.5">
                  <span className="font-medium text-[#1f3864]">{diff.field}:</span>
                  <div className="flex flex-wrap items-center gap-1.5 pl-2">
                    <span className="rounded bg-[#fef2f2] px-1.5 py-0.5 text-[#991b1b] line-through">
                      {diff.old}
                    </span>
                    <span className="text-[#6b7280]" aria-hidden={true}>→</span>
                    <span className="rounded bg-[#f0fdf4] px-1.5 py-0.5 font-medium text-[#166534]">
                      {diff.new}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
          <div className="rounded-lg bg-[#F7F7F5] px-3.5 py-2.5 text-xs text-[#1a1a1a] space-y-1">
            <div>
              <span className="font-semibold">Name:</span> {draft.name}
            </div>
            <div>
              <span className="font-semibold">Address:</span> {formattedAddress}
            </div>
            {draft.email && (
              <div>
                <span className="font-semibold">Email:</span> {draft.email}
              </div>
            )}
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-2.5">
          <div>
            <label htmlFor={`client-name-${initialClient.name}`} className="block text-xs font-medium text-[#374151] mb-1">
              Client Name
            </label>
            <input
              id={`client-name-${initialClient.name}`}
              type="text"
              value={draft.name}
              onChange={(e) => setDraft((p) => ({ ...p, name: e.target.value }))}
              className="w-full min-h-[40px] rounded-lg border border-[#d1d5db] px-3 py-1.5 text-xs text-[#1a1a1a]"
            />
          </div>
          <div>
            <label htmlFor={`client-l1-${initialClient.name}`} className="block text-xs font-medium text-[#374151] mb-1">
              Address Line 1
            </label>
            <input
              id={`client-l1-${initialClient.name}`}
              type="text"
              value={draft.address_line1}
              onChange={(e) => setDraft((p) => ({ ...p, address_line1: e.target.value }))}
              className="w-full min-h-[40px] rounded-lg border border-[#d1d5db] px-3 py-1.5 text-xs text-[#1a1a1a]"
            />
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <div>
              <label htmlFor={`client-l2-${initialClient.name}`} className="block text-xs font-medium text-[#374151] mb-1">
                Address Line 2
              </label>
              <input
                id={`client-l2-${initialClient.name}`}
                type="text"
                value={draft.address_line2}
                onChange={(e) => setDraft((p) => ({ ...p, address_line2: e.target.value }))}
                className="w-full min-h-[40px] rounded-lg border border-[#d1d5db] px-3 py-1.5 text-xs text-[#1a1a1a]"
              />
            </div>
            <div>
              <label htmlFor={`client-email-${initialClient.name}`} className="block text-xs font-medium text-[#374151] mb-1">
                Client Email
              </label>
              <input
                id={`client-email-${initialClient.name}`}
                type="email"
                value={draft.email}
                onChange={(e) => setDraft((p) => ({ ...p, email: e.target.value }))}
                placeholder="client@company.com"
                className="w-full min-h-[40px] rounded-lg border border-[#d1d5db] px-3 py-1.5 text-xs text-[#1a1a1a]"
              />
            </div>
          </div>
        </div>
      )}

      {cardError && (
        <p role="alert" className="text-xs text-[#b91c1c]">
          {cardError}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2 pt-1">
        <button
          type="button"
          onClick={handleConfirmSave}
          disabled={isSaving || !draft.name.trim() || !draft.address_line1.trim()}
          className="inline-flex min-h-[44px] items-center justify-center gap-1.5 rounded-lg bg-[#1f3864] px-3.5 py-2 text-xs font-medium text-white hover:bg-[#162b50] disabled:opacity-60 transition-colors"
        >
          {isSaving && <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden={true} />}
          {isSaving ? "Saving..." : "Save Client to Sheet"}
        </button>
        <button
          type="button"
          onClick={() => setIsEditing((v) => !v)}
          disabled={isSaving}
          className="inline-flex min-h-[44px] items-center justify-center rounded-lg border border-[#d1d5db] bg-white px-3.5 py-2 text-xs font-medium text-[#374151] hover:bg-[#f3f4f6] transition-colors"
        >
          {isEditing ? "Done Editing" : "Edit Details"}
        </button>
        <button
          type="button"
          onClick={onDismiss}
          disabled={isSaving}
          className="inline-flex min-h-[44px] items-center justify-center rounded-lg px-3 py-2 text-xs font-medium text-[#4b5563] hover:text-[#1a1a1a]"
        >
          Skip
        </button>
      </div>
    </div>
  );
}

export default function InvoiceGeneratorPage() {
  const {
    firmId,
    userId,
    isLoading: isFirmLoading,
    workbookId,
    setCloudLedgerConfig,
  } = useFirmStore();

  const [userName, setUserName] = useState("User");
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [status, setStatus] = useState<Status>("idle");
  const [errorMessage, setErrorMessage] = useState("");
  const [successFile, setSuccessFile] = useState("");
  const [hasGoogleSession, setHasGoogleSession] = useState(false);
  const [authorizingGoogle, setAuthorizingGoogle] = useState(false);

  const invoiceIdRef = useRef<string>("");
  const chatBottomRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [loadingText, setLoadingText] = useState("");

  const apiUrl = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

  useEffect(() => {
    setHasGoogleSession(Boolean(getStoredGoogleAccessToken()));
  }, []);

  // Sync linked `workbook_id` from firm_settings so teammates automatically discover the firm's Google Sheet
  useEffect(() => {
    if (!firmId) return;
    let cancelled = false;
    async function syncFirmStorageConfig() {
      try {
        const res = await fetch(`${apiUrl}/api/firms/${firmId}/settings`);
        if (!res.ok) return;
        const data = await res.json();
        if (!cancelled && data) {
          setCloudLedgerConfig({
            storageProvider: data.workbook_id ? "google" : null,
            workbookId: data.workbook_id || null,
            invoicesFolderId: data.invoices_folder_id || null,
          });
        }
      } catch {
        // Handled cleanly by banner if backend is unreachable
      }
    }
    syncFirmStorageConfig();
    return () => {
      cancelled = true;
    };
  }, [firmId, apiUrl, setCloudLedgerConfig]);

  useEffect(() => {
    if (!isLoading) return;
    const steps = [
      "Checking your firm's Google Sheet...",
      "Processing your request...",
      "Finalizing ledger update...",
    ];
    let stepIndex = 0;
    setLoadingText(steps[0]);

    const interval = setInterval(() => {
      stepIndex += 1;
      if (stepIndex < steps.length) {
        setLoadingText(steps[stepIndex]);
      } else {
        clearInterval(interval);
      }
    }, 4500);

    return () => clearInterval(interval);
  }, [isLoading]);

  const handleAuthorizeGoogle = () => {
    setAuthorizingGoogle(true);
    setErrorMessage("");
    try {
      startGoogleOAuthRedirect({ intent: "authorize_for_agent" });
    } catch (err: unknown) {
      setAuthorizingGoogle(false);
      setErrorMessage(
        err instanceof Error
          ? err.message
          : "Google authorization could not be started."
      );
      setStatus("error");
    }
  };

  const handleDownloadDashboard = async (elementId: string) => {
    const element = document.getElementById(elementId);
    if (!element) return;

    try {
      const canvas = await html2canvas(element, {
        scale: 2,
        backgroundColor: "#ffffff",
        useCORS: true,
      });

      const dataUrl = canvas.toDataURL("image/png");
      const link = document.createElement("a");
      link.download = `Financial_Dashboard_${Date.now()}.png`;
      link.href = dataUrl;
      link.click();
    } catch (err) {
      console.error("Failed to download charts:", err);
    }
  };

  const fetchNewInvoiceId = useCallback(async () => {
    if (!firmId) return;
    try {
      const res = await fetch(`${apiUrl}/api/firms/${firmId}/get-next-invoice-id`);
      const data = await res.json();
      if (data.invoice_id) {
        invoiceIdRef.current = data.invoice_id;
      }
    } catch {
      // Backend fallback generates ID safely if pre-fetch fails
    }
  }, [firmId, apiUrl]);

  useEffect(() => {
    if (!userId) return;
    const fetchName = async () => {
      const { data } = await supabase
        .from("profiles")
        .select("full_name")
        .eq("id", userId)
        .single();
      if (data?.full_name) {
        setUserName(data.full_name);
      }
    };
    fetchName();
  }, [userId]);

  useEffect(() => {
    chatBottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, status]);

  useEffect(() => {
    if (firmId) {
      inputRef.current?.focus();
      fetchNewInvoiceId();
    }
  }, [firmId, fetchNewInvoiceId]);

  const handleSend = async () => {
    const text = input.trim();
    if (!text || isLoading || !firmId) return;

    if (!workbookId) {
      setErrorMessage(
        "No Google Sheet is linked to your firm yet. Open Firm Settings first to link or create your ledger spreadsheet."
      );
      setStatus("error");
      return;
    }

    const googleToken = getStoredGoogleAccessToken();
    if (!googleToken) {
      setErrorMessage(
        "Your browser session needs Google Sheets & Drive permission. Click Authorize Google Session below to continue."
      );
      setStatus("error");
      return;
    }

    const userMsg: Message = { id: uid(), role: "user", text };
    const previousMessages = [...messages];
    setMessages((prev) => [...prev, userMsg]);
    setInput("");
    setStatus("idle");
    setErrorMessage("");
    setSuccessFile("");

    if (inputRef.current) inputRef.current.style.height = "46px";

    const promptPayload = buildPromptPayload(previousMessages, text, invoiceIdRef.current);
    setIsLoading(true);

    try {
      const response = await fetch(`${apiUrl}/api/firms/${firmId}/prompt-to-invoice`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Storage-Provider": "google",
          "X-Storage-Token": googleToken,
        },
        body: JSON.stringify({
          prompt: promptPayload,
          user_id: userId,
          user_name: userName,
        }),
      });

      if (!response.ok) {
        let detail = `Request failed (HTTP ${response.status})`;
        try {
          const err = await response.json();
          if (err?.code === "STORAGE_AUTH_REQUIRED" || response.status === 401) {
            clearStoredGoogleAccessToken();
            setHasGoogleSession(false);
          }
          detail = err?.message || err?.detail || detail;
        } catch {
          // Non-JSON error body
        }
        throw new Error(detail);
      }

      const contentType = response.headers.get("Content-Type") ?? "";

      if (contentType.includes("application/json")) {
        const data = await response.json();

        if (data.status === "success") {
          setStatus("success");
          setSuccessFile(data.message);
        } else if (data.status === "analytics_dashboard") {
          const aiMsg: Message = {
            id: uid(),
            role: "ai",
            text: data.executive_summary,
            dashboardData: data.charts,
          };
          setMessages((prev) => [...prev, aiMsg]);
          setStatus("idle");
        } else {
          const aiMsg: Message = {
            id: uid(),
            role: "ai",
            text: data.message || "Please clarify your request.",
          };
          setMessages((prev) => [...prev, aiMsg]);
          setStatus("idle");
        }
      } else if (contentType.includes("application/pdf")) {
        const emailSentTo = response.headers.get("X-Email-Status");
        const driveInvoiceUrl = response.headers.get("X-Drive-Invoice-Url") || undefined;
        const pendingClient = decodeBase64Json<PendingClientSavePayload>(
          response.headers.get("X-Pending-Client-Save")
        );

        let filename = `invoice_${Date.now()}.pdf`;
        const contentDisposition = response.headers.get("Content-Disposition");
        if (contentDisposition) {
          const match = contentDisposition.match(/filename[^;=\n]*=((['"]).*?\2|[^;\n]*)/);
          if (match?.[1]) {
            filename = match[1].replace(/['"]/g, "");
          }
        }

        const blob = await response.blob();
        const url = URL.createObjectURL(blob);

        let finalMessage = "Generated your invoice PDF and logged the earning in your Google Sheet.";
        if (emailSentTo) {
          finalMessage = `Generated your invoice PDF, logged it in your Google Sheet, and emailed a copy to ${emailSentTo}.`;
        }

        const aiMsg: Message = {
          id: uid(),
          role: "ai",
          text: finalMessage,
          fileUrl: url,
          fileName: filename,
          driveUrl: driveInvoiceUrl,
          pendingClient,
          clientSaveState: pendingClient ? "pending" : undefined,
        };

        setMessages((prev) => [...prev, aiMsg]);
        setStatus("idle");
        fetchNewInvoiceId();
      } else {
        throw new Error(`Unexpected response format: ${contentType}`);
      }
    } catch (err: unknown) {
      setErrorMessage(
        err instanceof Error ? err.message : "Request failed. Check your connection and try again."
      );
      setStatus("error");
    } finally {
      setIsLoading(false);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const handleReset = () => {
    setMessages([]);
    setInput("");
    setStatus("idle");
    setErrorMessage("");
    setSuccessFile("");
    fetchNewInvoiceId();
    setTimeout(() => inputRef.current?.focus(), 50);
  };

  if (isFirmLoading) {
    return (
      <div className="min-h-screen w-full flex flex-col justify-center items-center bg-[#F7F7F5] gap-3">
        <Loader2 className="h-7 w-7 animate-spin text-[#1f3864]" aria-hidden={true} />
        <p className="text-sm text-[#4b5563]">Loading billing workspace...</p>
      </div>
    );
  }

  if (!firmId) {
    return (
      <div className="min-h-screen w-full flex flex-col justify-center items-center bg-[#F7F7F5] gap-4 px-4 text-center">
        <AlertCircle className="h-10 w-10 text-[#b91c1c]" aria-hidden={true} />
        <h1 className="text-xl font-semibold text-[#1a1a1a]">Sign-In Required</h1>
        <p className="text-sm text-[#4b5563]">Sign in to access your firm&apos;s billing workspace.</p>
        <Link
          href="/login"
          className="mt-1 inline-flex min-h-[44px] items-center justify-center px-5 py-2.5 bg-[#1f3864] text-white rounded-lg text-sm font-medium hover:bg-[#162b50] transition-colors"
        >
          Go to Sign In
        </Link>
      </div>
    );
  }

  return (
    <div className="min-h-screen flex flex-col bg-[#F7F7F5] font-sans">
      <DashboardHeader />

      <main className="flex-1 flex flex-col items-center justify-center px-4 py-8">
        <div className="mb-5 text-center w-full max-w-4xl">
          <h1 className="text-2xl font-bold tracking-tight text-[#1a1a1a]">
            Firm Billing &amp; Financial Ledger
          </h1>
          <p className="mt-1 text-sm text-[#4b5563] max-w-md mx-auto">
            Draft client invoices, record firm expenses, and generate visual financial breakdowns directly from your Google Sheet.
          </p>
        </div>

        {/* Cloud Ledger Connection Bar */}
        <div className="w-full max-w-4xl mb-4">
          {!workbookId ? (
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl border border-[#f59e0b]/40 bg-[#fffbeb] px-4 py-3 text-sm text-[#78350f]">
              <div className="flex items-center gap-2.5">
                <AlertCircle className="w-4 h-4 shrink-0 text-[#b45309]" aria-hidden={true} />
                <span>
                  Link your firm&apos;s Google Sheet and Google Drive folder before drafting invoices or logging expenses.
                </span>
              </div>
              <Link
                href="/settings"
                className="inline-flex min-h-[44px] shrink-0 items-center justify-center rounded-lg bg-[#1f3864] px-4 py-2 text-xs font-medium text-white hover:bg-[#162b50] transition-colors"
              >
                Link Google Sheet in Settings
              </Link>
            </div>
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#e5e7eb] bg-white px-4 py-2.5 text-xs text-[#374151]">
              <div className="flex items-center gap-2">
                <FileSpreadsheet className="w-4 h-4 text-[#1f3864]" aria-hidden={true} />
                <span>
                  Google Sheet linked{" "}
                  <strong className={hasGoogleSession ? "text-[#166534]" : "text-[#92400e]"}>
                    ({hasGoogleSession ? "session authorized" : "session authorization needed"})
                  </strong>
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-3">
                {!hasGoogleSession && (
                  <button
                    type="button"
                    onClick={handleAuthorizeGoogle}
                    disabled={authorizingGoogle}
                    className="inline-flex min-h-[38px] items-center gap-1.5 rounded-lg bg-[#1f3864] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#162b50] disabled:opacity-60 transition-colors"
                  >
                    {authorizingGoogle && <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden={true} />}
                    {authorizingGoogle ? "Authorizing..." : "Authorize Google Session"}
                  </button>
                )}
                <a
                  href={`https://docs.google.com/spreadsheets/d/${workbookId}/edit`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex min-h-[38px] items-center gap-1 text-xs font-medium text-[#1f3864] underline underline-offset-4 hover:text-[#162b50]"
                >
                  <ExternalLink className="w-3.5 h-3.5" aria-hidden={true} />
                  Open Firm Sheet
                </a>
              </div>
            </div>
          )}
        </div>

        <div className="w-full max-w-4xl bg-white border border-[#e5e7eb] rounded-2xl shadow-sm flex flex-col overflow-hidden">
          <div className="overflow-y-auto px-5 py-6 space-y-5 min-h-[430px] max-h-[650px]">
            {messages.length === 0 && !isLoading && status !== "error" && (
              <div className="h-full flex flex-col items-center justify-center text-center py-8 gap-3">
                <div className="w-11 h-11 rounded-full bg-[#1f3864]/10 flex items-center justify-center">
                  <Scale className="w-5 h-5 text-[#1f3864]" aria-hidden={true} />
                </div>
                <p className="text-sm text-[#4b5563] max-w-sm leading-relaxed">
                  Enter an invoice instruction, record an office expense, or request a monthly revenue and expense chart.
                </p>
                <div className="mt-1 flex flex-col gap-2 w-full max-w-md">
                  {[
                    "Draft an invoice for ₹30,000 for Legal Advisory Services",
                    "Log an office expense of ₹5,000 to BESCOM for electricity",
                    "Show a monthly breakdown of our earnings and expenses",
                  ].map((examplePrompt) => (
                    <button
                      key={examplePrompt}
                      type="button"
                      onClick={() => {
                        setInput(examplePrompt);
                        inputRef.current?.focus();
                      }}
                      className="min-h-[44px] text-xs text-left text-[#374151] bg-[#F7F7F5] hover:bg-[#ededeb] border border-[#d1d5db] rounded-lg px-3.5 py-2.5 transition-colors focus:outline-none focus:ring-2 focus:ring-[#1f3864]/25"
                    >
                      &ldquo;{examplePrompt}&rdquo;
                    </button>
                  ))}
                </div>
              </div>
            )}

            {messages.map((msg) => (
              <div
                key={msg.id}
                className={`flex ${msg.role === "user" ? "justify-end" : "justify-start"}`}
              >
                {msg.role === "ai" && (
                  <div className="w-7 h-7 rounded-full bg-[#1f3864]/10 flex items-center justify-center mr-3 mt-0.5 shrink-0">
                    <Scale className="w-3.5 h-3.5 text-[#1f3864]" aria-hidden={true} />
                  </div>
                )}
                <div
                  className={`${
                    msg.dashboardData ? "w-full" : "max-w-[82%]"
                  } rounded-2xl px-5 py-3.5 text-sm leading-relaxed whitespace-pre-wrap ${
                    msg.role === "user"
                      ? "bg-[#1f3864] text-white rounded-tr-sm"
                      : "bg-[#F7F7F5] text-[#1a1a1a] rounded-tl-sm border border-[#e5e7eb]"
                  }`}
                >
                  {msg.text}

                  {msg.dashboardData && (
                    <div className="mt-5 w-full">
                      <div className="flex flex-wrap justify-between items-center gap-2 mb-4 px-1">
                        <span className="text-xs font-semibold text-[#1f3864]">
                          Financial Analysis
                        </span>
                        <button
                          type="button"
                          onClick={() => handleDownloadDashboard(`dashboard-${msg.id}`)}
                          className="inline-flex min-h-[40px] items-center gap-1.5 text-xs font-medium text-white bg-[#1f3864] hover:bg-[#162b50] px-3.5 py-2 rounded-lg transition-colors"
                        >
                          <FileDown className="w-3.5 h-3.5" aria-hidden={true} />
                          Save Charts as PNG
                        </button>
                      </div>

                      <div
                        id={`dashboard-${msg.id}`}
                        className="space-y-6 w-full bg-white p-4 rounded-xl border border-[#e5e7eb]"
                      >
                        {msg.dashboardData.map((chart, index) => (
                          <div
                            key={index}
                            className="p-5 bg-[#F7F7F5] rounded-xl border border-[#e5e7eb]"
                          >
                            <h2 className="text-sm font-semibold text-[#1f3864] mb-5 text-center">
                              {chart.title}
                            </h2>
                            <div className="h-[280px] w-full">
                              <ResponsiveContainer width="100%" height="100%">
                                {chart.chart_type === "bar" ? (
                                  <BarChart
                                    data={chart.data}
                                    margin={{ top: 10, right: 10, left: 0, bottom: 5 }}
                                  >
                                    <CartesianGrid
                                      strokeDasharray="3 3"
                                      vertical={false}
                                      stroke="#e5e7eb"
                                    />
                                    <XAxis
                                      dataKey={chart.x_key || "period"}
                                      stroke="#4b5563"
                                      fontSize={11}
                                      tickLine={false}
                                      axisLine={false}
                                      dy={10}
                                    />
                                    <YAxis
                                      stroke="#4b5563"
                                      fontSize={11}
                                      tickLine={false}
                                      axisLine={false}
                                      tickFormatter={formatYAxisValue}
                                      width={55}
                                    />
                                    <Tooltip
                                      cursor={{ fill: "#f3f4f6" }}
                                      contentStyle={{
                                        borderRadius: "8px",
                                        border: "1px solid #d1d5db",
                                        fontSize: "13px",
                                      }}
                                      formatter={(v: unknown) => [
                                        `₹${Number(v).toLocaleString()}`,
                                        undefined,
                                      ]}
                                    />
                                    <Legend
                                      wrapperStyle={{ fontSize: "12px", paddingTop: "15px" }}
                                    />
                                    {chart.data_keys?.map((key, i) => (
                                      <Bar
                                        key={key}
                                        name={key}
                                        dataKey={key}
                                        fill={CHART_COLORS[i % CHART_COLORS.length]}
                                        radius={[4, 4, 0, 0]}
                                        maxBarSize={45}
                                      />
                                    ))}
                                  </BarChart>
                                ) : chart.chart_type === "line" ? (
                                  <LineChart
                                    data={chart.data}
                                    margin={{ top: 10, right: 10, left: 0, bottom: 5 }}
                                  >
                                    <CartesianGrid
                                      strokeDasharray="3 3"
                                      vertical={false}
                                      stroke="#e5e7eb"
                                    />
                                    <XAxis
                                      dataKey={chart.x_key || "period"}
                                      stroke="#4b5563"
                                      fontSize={11}
                                      tickLine={false}
                                      axisLine={false}
                                      dy={10}
                                    />
                                    <YAxis
                                      stroke="#4b5563"
                                      fontSize={11}
                                      tickLine={false}
                                      axisLine={false}
                                      tickFormatter={formatYAxisValue}
                                      width={55}
                                    />
                                    <Tooltip
                                      contentStyle={{
                                        borderRadius: "8px",
                                        border: "1px solid #d1d5db",
                                        fontSize: "13px",
                                      }}
                                      formatter={(v: unknown) => [
                                        `₹${Number(v).toLocaleString()}`,
                                        undefined,
                                      ]}
                                    />
                                    <Legend
                                      wrapperStyle={{ fontSize: "12px", paddingTop: "15px" }}
                                    />
                                    {chart.data_keys?.map((key, i) => (
                                      <Line
                                        key={key}
                                        type="monotone"
                                        name={key}
                                        dataKey={key}
                                        stroke={CHART_COLORS[i % CHART_COLORS.length]}
                                        strokeWidth={2.5}
                                        dot={{ r: 4 }}
                                        activeDot={{ r: 6 }}
                                      />
                                    ))}
                                  </LineChart>
                                ) : (
                                  <PieChart>
                                    <Pie
                                      data={chart.data}
                                      cx="50%"
                                      cy="50%"
                                      innerRadius={70}
                                      outerRadius={90}
                                      paddingAngle={4}
                                      dataKey="value"
                                      nameKey="name"
                                    >
                                      {chart.data.map((entry, i) => (
                                        <Cell
                                          key={`cell-${i}`}
                                          fill={CHART_COLORS[i % CHART_COLORS.length]}
                                          name={String(entry.name || "")}
                                        />
                                      ))}
                                    </Pie>
                                    <Tooltip
                                      contentStyle={{
                                        borderRadius: "8px",
                                        border: "1px solid #d1d5db",
                                        fontSize: "13px",
                                      }}
                                      formatter={(v: unknown, name: unknown) => [
                                        `₹${Number(v).toLocaleString()}`,
                                        String(name || ""),
                                      ]}
                                    />
                                    <Legend
                                      wrapperStyle={{ fontSize: "12px", paddingTop: "15px" }}
                                    />
                                  </PieChart>
                                )}
                              </ResponsiveContainer>
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {(msg.fileUrl || msg.driveUrl) && (
                    <div className="mt-4 flex flex-wrap items-center gap-2.5">
                      {msg.fileUrl && (
                        <a
                          href={msg.fileUrl}
                          download={msg.fileName}
                          className="inline-flex min-h-[44px] items-center gap-2 bg-white border border-[#d1d5db] text-[#1f3864] px-4 py-2 rounded-lg text-xs font-medium hover:bg-[#f3f4f6] transition-colors"
                        >
                          <FileDown className="w-4 h-4" aria-hidden={true} />
                          Download {msg.fileName}
                        </a>
                      )}
                      {msg.driveUrl && (
                        <a
                          href={msg.driveUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex min-h-[44px] items-center gap-1.5 bg-[#1f3864] text-white px-4 py-2 rounded-lg text-xs font-medium hover:bg-[#162b50] transition-colors"
                        >
                          <ExternalLink className="w-3.5 h-3.5" aria-hidden={true} />
                          Open PDF in Google Drive
                        </a>
                      )}
                    </div>
                  )}

                  {msg.pendingClient && msg.clientSaveState && (
                    <PendingClientSaveCard
                      firmId={firmId}
                      apiUrl={apiUrl}
                      initialClient={msg.pendingClient}
                      saveState={msg.clientSaveState}
                      onMarkedSaved={() =>
                        setMessages((prev) =>
                          prev.map((item) =>
                            item.id === msg.id
                              ? { ...item, clientSaveState: "saved" }
                              : item
                          )
                        )
                      }
                      onDismiss={() =>
                        setMessages((prev) =>
                          prev.map((item) =>
                            item.id === msg.id
                              ? { ...item, clientSaveState: "dismissed" }
                              : item
                          )
                        )
                      }
                      onAuthExpired={() => setHasGoogleSession(false)}
                    />
                  )}
                </div>
              </div>
            ))}

            {isLoading && (
              <div className="flex justify-start mb-4" role="status">
                <div className="bg-[#F7F7F5] text-[#374151] rounded-2xl px-5 py-3 text-[14px] flex items-center gap-3 border border-[#e5e7eb]">
                  <Loader2 className="h-4 w-4 animate-spin text-[#1f3864]" aria-hidden={true} />
                  <span className="font-medium">{loadingText}</span>
                </div>
              </div>
            )}

            {status === "success" && (
              <div className="flex justify-start" role="status">
                <div className="w-7 h-7 rounded-full bg-[#dcfce7] flex items-center justify-center mr-3 mt-0.5 shrink-0">
                  <CheckCircle2 className="w-4 h-4 text-[#166534]" aria-hidden={true} />
                </div>
                <div className="bg-[#f0fdf4] border border-[#bbf7d0] rounded-2xl rounded-tl-sm px-5 py-4 max-w-[80%]">
                  <p className="text-sm font-semibold text-[#166534] flex items-center gap-2">
                    <CheckCircle2 className="w-4 h-4" aria-hidden={true} />
                    Completed
                  </p>
                  <p className="text-sm text-[#14532d] mt-1 whitespace-pre-wrap leading-relaxed">
                    {successFile}
                  </p>
                  <button
                    type="button"
                    onClick={handleReset}
                    className="mt-3 min-h-[38px] text-sm font-medium text-[#166534] underline underline-offset-4 hover:text-[#14532d] transition-colors"
                  >
                    Start a new request
                  </button>
                </div>
              </div>
            )}

            <div ref={chatBottomRef} />
          </div>

          <div className="border-t border-[#e5e7eb]" />

          {status === "error" && errorMessage && (
            <div
              role="alert"
              className="mx-4 mt-3 flex items-start gap-2.5 rounded-lg border border-[#fecaca] bg-[#fef2f2] px-4 py-3"
            >
              <AlertCircle className="w-4 h-4 text-[#b91c1c] mt-0.5 shrink-0" aria-hidden={true} />
              <div className="flex-1">
                <p className="text-sm font-medium text-[#991b1b] leading-snug">{errorMessage}</p>
                <div className="mt-2 flex flex-wrap items-center gap-3">
                  {!hasGoogleSession && workbookId && (
                    <button
                      type="button"
                      onClick={handleAuthorizeGoogle}
                      className="min-h-[36px] rounded-md bg-[#1f3864] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#162b50]"
                    >
                      Authorize Google Session
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => setStatus("idle")}
                    className="min-h-[36px] text-xs font-semibold text-[#991b1b] underline underline-offset-2 hover:text-[#7f1d1d]"
                  >
                    Dismiss
                  </button>
                </div>
              </div>
            </div>
          )}

          <div className="px-5 py-4 flex items-end gap-3 bg-white">
            <label htmlFor="billing-prompt-input" className="sr-only">
              Billing or financial ledger instruction
            </label>
            <textarea
              id="billing-prompt-input"
              ref={inputRef}
              value={input}
              onChange={(e) => {
                setInput(e.target.value);
                if (status === "error") setStatus("idle");
                e.target.style.height = "auto";
                e.target.style.height = Math.min(e.target.scrollHeight, 120) + "px";
              }}
              onKeyDown={handleKeyDown}
              disabled={isLoading}
              placeholder={
                messages.length === 0
                  ? "Describe an invoice, record an expense, or ask for a financial report..."
                  : "Reply with the requested details..."
              }
              rows={1}
              className={`flex-1 resize-none rounded-xl border px-4 py-3 text-sm text-[#111827] placeholder-[#6b7280] leading-relaxed focus:outline-none focus:ring-2 focus:ring-[#1f3864]/25 focus:border-[#1f3864] transition-colors overflow-hidden disabled:bg-[#f9fafb] ${
                status === "error" ? "border-[#fca5a5]" : "border-[#d1d5db]"
              }`}
              style={{ height: "46px" }}
            />
            <button
              type="button"
              onClick={handleSend}
              disabled={isLoading || !input.trim()}
              aria-label="Send billing instruction"
              className={`shrink-0 inline-flex items-center justify-center w-[46px] h-[46px] rounded-xl transition-colors focus:outline-none focus:ring-2 focus:ring-[#1f3864]/30 focus:ring-offset-2 ${
                isLoading || !input.trim()
                  ? "bg-[#f3f4f6] text-[#6b7280] border border-[#e5e7eb]"
                  : "bg-[#1f3864] text-white hover:bg-[#162b50]"
              }`}
            >
              {isLoading ? (
                <Loader2 className="w-5 h-5 animate-spin" aria-hidden={true} />
              ) : (
                <Send className="w-4 h-4 ml-0.5" aria-hidden={true} />
              )}
            </button>
          </div>

          <p className="text-center text-[12px] font-medium text-[#4b5563] pb-4 bg-white">
            Press Enter to send · Shift+Enter for a new line
          </p>
        </div>

        <p className="mt-7 text-xs font-medium text-[#4b5563]">
          Legal billing &amp; firm-owned cloud ledger workspace
        </p>
      </main>
    </div>
  );
}
