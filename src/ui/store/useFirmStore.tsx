import { create } from "zustand";
import { persist } from "zustand/middleware";

interface FirmAuthAndStorageState {
  userId: string | null;
  firmId: string | null;
  isLoading: boolean;
  storageProvider: "google" | null;
  workbookId: string | null;
  invoicesFolderId: string | null;

  setAuth: (userId: string | null, firmId: string | null) => void;
  setFirmId: (id: string | null) => void;
  setLoading: (loading: boolean) => void;
  setCloudLedgerConfig: (config: {
    storageProvider: "google" | null;
    workbookId: string | null;
    invoicesFolderId: string | null;
  }) => void;
}

export const useFirmStore = create<FirmAuthAndStorageState>()(
  persist(
    (set) => ({
      userId: null,
      firmId: null,
      isLoading: true,
      storageProvider: null,
      workbookId: null,
      invoicesFolderId: null,

      setAuth: (userId, firmId) =>
        set((prev) => ({
          userId,
          firmId,
          isLoading: false,
          ...(userId === null
            ? { storageProvider: null, workbookId: null, invoicesFolderId: null }
            : {
                storageProvider: prev.storageProvider,
                workbookId: prev.workbookId,
                invoicesFolderId: prev.invoicesFolderId,
              }),
        })),

      setFirmId: (id) => set({ firmId: id }),

      setLoading: (loading) => set({ isLoading: loading }),

      setCloudLedgerConfig: ({ storageProvider, workbookId, invoicesFolderId }) =>
        set({ storageProvider, workbookId, invoicesFolderId }),
    }),
    {
      name: "ledger-auth-storage",
      // Exclude `isLoading` from localStorage so page loads start cleanly
      partialize: (state) => ({
        userId: state.userId,
        firmId: state.firmId,
        storageProvider: state.storageProvider,
        workbookId: state.workbookId,
        invoicesFolderId: state.invoicesFolderId,
      }),
    }
  )
);
