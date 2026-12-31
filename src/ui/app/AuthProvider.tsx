"use client";

import { useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";
import { supabase } from "./lib/supabaseClient";
import { useFirmStore } from "../store/useFirmStore";

const PUBLIC_ROUTES = new Set(["/", "/login"]);

type AuthGateStatus = "loading" | "unauthenticated" | "pending" | "approved";

export default function AuthProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const setAuth = useFirmStore((state) => state.setAuth);

  const [gateStatus, setGateStatus] = useState<AuthGateStatus>("loading");
  const [userRole, setUserRole] = useState<string | null>(null);

  useEffect(() => {
    let active = true;

    const loadUserData = async (userId: string, retries = 3) => {
      try {
        const { data, error } = await supabase
          .from("profiles")
          .select("firm_id, status, role")
          .eq("id", userId)
          .maybeSingle();

        if (error) throw error;
        if (!data) throw new Error("Profile not created yet");
        if (!active) return;

        setAuth(userId, data.firm_id);
        setUserRole(data.role || "member");
        setGateStatus(data.status === "approved" ? "approved" : "pending");
      } catch (error: unknown) {
        if (!active) return;
        if (retries > 0) {
          setTimeout(() => loadUserData(userId, retries - 1), 500);
        } else {
          console.error(
            "Error fetching user profile:",
            error instanceof Error ? error.message : error
          );
          setAuth(userId, null);
          setUserRole(null);
          setGateStatus("pending");
        }
      }
    };

    supabase.auth.getSession().then(({ data: { session } }) => {
      if (!active) return;
      if (session?.user) {
        loadUserData(session.user.id);
      } else {
        setAuth(null, null);
        setUserRole(null);
        setGateStatus("unauthenticated");
      }
    });

    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange((_event, session) => {
      if (!active) return;
      if (session?.user) {
        setGateStatus("loading");
        loadUserData(session.user.id);
      } else {
        setAuth(null, null);
        setUserRole(null);
        setGateStatus("unauthenticated");
      }
    });

    return () => {
      active = false;
      subscription.unsubscribe();
    };
  }, [setAuth]);

  const isPublicRoute = PUBLIC_ROUTES.has(pathname || "/");

  useEffect(() => {
    if (isPublicRoute || gateStatus === "loading") return;

    if (gateStatus === "unauthenticated") {
      router.replace("/login");
    } else if (gateStatus === "pending" && pathname !== "/pending") {
      router.replace("/pending");
    } else if (gateStatus === "approved" && pathname === "/team" && userRole !== "admin") {
      router.replace("/agent");
    }
  }, [isPublicRoute, gateStatus, pathname, userRole, router]);

  if (!isPublicRoute) {
    if (
      gateStatus === "loading" ||
      gateStatus === "unauthenticated" ||
      (gateStatus === "pending" && pathname !== "/pending") ||
      (gateStatus === "approved" && pathname === "/team" && userRole !== "admin")
    ) {
      return (
        <div className="min-h-screen w-full flex flex-col items-center justify-center bg-[#F7F7F5] gap-3">
          <Loader2 className="h-7 w-7 animate-spin text-[#1f3864]" aria-hidden={true} />
          <p className="text-sm text-[#4b5563]">Verifying access...</p>
        </div>
      );
    }
  }

  return <>{children}</>;
}
