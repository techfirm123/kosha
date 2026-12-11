import { useCallback, useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import "./DocumentImportPanel.css";

type DocumentImportPanelProps = {
  coreReady?: boolean;
};

type CoreApiResponse = {
  statusCode: number;
  payload: unknown;
};

type DocumentRecord = {
  id: string;
  original_filename: string;
  file_extension: string;
  media_type: string | null;
  size_bytes: number;
  sha256: string;
  storage_key: string;
  status: "imported" | "processing" | "ready" | "failed" | string;
  error_code: string | null;
  created_at: string;
  updated_at: string;
  processed_at: string | null;
};

type Feedback = {
  kind: "success" | "error";
  message: string;
};

function asRecord(value: unknown): Record<string, unknown> | null {
  if (
    typeof value === "object" &&
    value !== null &&
    !Array.isArray(value)
  ) {
    return value as Record<string, unknown>;
  }

  return null;
}

function getApiMessage(
  payload: unknown,
  fallback: string,
): string {
  const root = asRecord(payload);

  if (!root) {
    return fallback;
  }

  const detail = root.detail;

  if (typeof detail === "string") {
    return detail;
  }

  const detailRecord = asRecord(detail);

  if (
    detailRecord &&
    typeof detailRecord.message === "string"
  ) {
    return detailRecord.message;
  }

  if (typeof root.message === "string") {
    return root.message;
  }

  return fallback;
}

function getErrorMessage(error: unknown): string {
  if (error instanceof Error) {
    return error.message;
  }

  if (typeof error === "string") {
    return error;
  }

  return "An unexpected error occurred.";
}

function formatFileSize(sizeBytes: number): string {
  if (!Number.isFinite(sizeBytes) || sizeBytes < 0) {
    return "Unknown size";
  }

  if (sizeBytes < 1024) {
    return `${sizeBytes} B`;
  }

  if (sizeBytes < 1024 * 1024) {
    return `${(sizeBytes / 1024).toFixed(1)} KiB`;
  }

  return `${(sizeBytes / (1024 * 1024)).toFixed(1)} MiB`;
}

function formatDocumentDate(value: string): string {
  const date = new Date(value);

  if (Number.isNaN(date.getTime())) {
    return value;
  }

  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

function getDocumentStatusLabel(status: string): string {
  switch (status) {
    case "ready":
      return "Ready";

    case "processing":
      return "Processing";

    case "failed":
      return "Needs attention";

    case "imported":
    default:
      return "Imported";
  }
}

function getDocumentStatusClass(status: string): string {
  switch (status) {
    case "ready":
      return "is-ready";

    case "processing":
      return "is-processing";

    case "failed":
      return "is-failed";

    case "imported":
    default:
      return "is-imported";
  }
}

function DocumentIcon({ size = 21 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z" />
      <path d="M14 2v6h6M8 13h8M8 17h5" />
    </svg>
  );
}

function UploadIcon() {
  return (
    <svg
      width="17"
      height="17"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.9"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M12 16V4" />
      <path d="m7 9 5-5 5 5" />
      <path d="M4 16v4h16v-4" />
    </svg>
  );
}

function RefreshIcon() {
  return (
    <svg
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M20 7v5h-5" />
      <path d="M4.9 16a8 8 0 0 0 13.4 1.6L20 12" />
      <path d="M4 17v-5h5" />
      <path d="M19.1 8A8 8 0 0 0 5.7 6.4L4 12" />
    </svg>
  );
}

function LockIcon() {
  return (
    <svg
      width="19"
      height="19"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <rect x="4" y="10" width="16" height="11" rx="2" />
      <path d="M8 10V7a4 4 0 1 1 8 0v3M12 14v3" />
    </svg>
  );
}

export function DocumentImportPanel({
  coreReady = true,
}: DocumentImportPanelProps) {
  const [documents, setDocuments] = useState<DocumentRecord[]>([]);
  const [totalDocuments, setTotalDocuments] = useState(0);

  const [isLoadingDocuments, setIsLoadingDocuments] =
    useState(false);

  const [hasLoadedDocuments, setHasLoadedDocuments] =
    useState(false);

  const [libraryError, setLibraryError] =
    useState<string | null>(null);

  const [isImporting, setIsImporting] = useState(false);
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  const loadDocuments = useCallback(async () => {
    if (!coreReady) {
      return;
    }

    setIsLoadingDocuments(true);
    setLibraryError(null);

    try {
      const response = await invoke<CoreApiResponse>(
        "list_documents",
      );

      if (
        response.statusCode < 200 ||
        response.statusCode >= 300
      ) {
        throw new Error(
          getApiMessage(
            response.payload,
            "The document library could not be retrieved.",
          ),
        );
      }

      const payload = asRecord(response.payload);

      if (!payload || !Array.isArray(payload.items)) {
        throw new Error(
          "Kosha returned an invalid document library response.",
        );
      }

      const items = payload.items as DocumentRecord[];

      setDocuments(items);

      setTotalDocuments(
        typeof payload.total === "number"
          ? payload.total
          : items.length,
      );
    } catch (error) {
      setLibraryError(
        `Unable to load your documents: ${getErrorMessage(error)}`,
      );
    } finally {
      setIsLoadingDocuments(false);
      setHasLoadedDocuments(true);
    }
  }, [coreReady]);

  useEffect(() => {
    if (coreReady) {
      void loadDocuments();
    }
  }, [coreReady, loadDocuments]);

  async function handleImport() {
    if (!coreReady || isImporting) {
      return;
    }

    setIsImporting(true);

    try {
      const response = await invoke<CoreApiResponse | null>(
        "import_document_from_picker",
      );

      // The native picker returns null when the user cancels.
      if (!response) {
        return;
      }

      if (
        response.statusCode >= 200 &&
        response.statusCode < 300
      ) {
        const payload = asRecord(response.payload);

        const filename =
          payload &&
          typeof payload.original_filename === "string"
            ? payload.original_filename
            : "Your document";

        setFeedback({
          kind: "success",
          message: `“${filename}” was imported into your local Knowledge library.`,
        });
      } else {
        setFeedback({
          kind: "error",
          message: getApiMessage(
            response.payload,
            "The document could not be imported.",
          ),
        });
      }

      // Refresh even after a duplicate response so the visible
      // library always reflects the persisted Core state.
      await loadDocuments();
    } catch (error) {
      setFeedback({
        kind: "error",
        message: `Unable to import the document: ${getErrorMessage(error)}`,
      });
    } finally {
      setIsImporting(false);
    }
  }

  function renderLibraryContent() {
    if (!coreReady) {
      return (
        <div className="document-library-state">
          <span className="document-library-state-icon">
            <span className="document-state-dot is-warning" />
          </span>

          <div>
            <strong>Kosha Core is starting</strong>
            <p>
              Your local document library will load when Core is ready.
            </p>
          </div>
        </div>
      );
    }

    if (isLoadingDocuments && documents.length === 0) {
      return (
        <div
          className="document-library-state"
          role="status"
          aria-live="polite"
        >
          <span className="document-loading-spinner" />

          <div>
            <strong>Loading your library</strong>
            <p>Retrieving your locally stored documents.</p>
          </div>
        </div>
      );
    }

    if (libraryError && documents.length === 0) {
      return (
        <div className="document-library-state is-error">
          <span className="document-library-state-icon">
            <span className="document-state-dot is-error" />
          </span>

          <div className="document-library-state-content">
            <strong>We couldn't load your library</strong>
            <p>{libraryError}</p>

            <button
              type="button"
              className="document-inline-action"
              onClick={() => void loadDocuments()}
              disabled={isLoadingDocuments}
            >
              Try again
            </button>
          </div>
        </div>
      );
    }

    if (documents.length === 0 && hasLoadedDocuments) {
      return (
        <div className="document-library-state">
          <span className="document-library-state-icon">
            <DocumentIcon size={22} />
          </span>

          <div>
            <strong>Your library is empty</strong>
            <p>
              Documents you import will appear here and remain available
              across Kosha restarts.
            </p>
          </div>
        </div>
      );
    }

    return (
      <div className="document-list">
        {documents.map((document) => {
          const extension = document.file_extension
            .replace(/^\./, "")
            .toUpperCase();

          return (
            <article
              className="document-list-item"
              key={document.id}
            >
              <div className="document-list-icon">
                <DocumentIcon />
              </div>

              <div className="document-list-main">
                <div className="document-list-name">
                  {document.original_filename}
                </div>

                <div className="document-list-metadata">
                  {extension && (
                    <span className="document-file-type">
                      {extension}
                    </span>
                  )}

                  <span>{formatFileSize(document.size_bytes)}</span>

                  <span className="document-metadata-separator">
                    ·
                  </span>

                  <time dateTime={document.created_at}>
                    {formatDocumentDate(document.created_at)}
                  </time>
                </div>
              </div>

              <span
                className={`document-status ${getDocumentStatusClass(
                  document.status,
                )}`}
              >
                <span className="document-status-dot" />
                {getDocumentStatusLabel(document.status)}
              </span>
            </article>
          );
        })}
      </div>
    );
  }

  return (
    <section className="knowledge-page">
      <header className="knowledge-heading">
        <div className="eyebrow">
          <span className="eyebrow-line" />
          YOUR PERSONAL KNOWLEDGE
        </div>

        <h1>Knowledge</h1>

        <p>
          Bring your documents into Kosha. Your files are copied into
          private local storage and remain on this device.
        </p>
      </header>

      <section
        className="document-import-card"
        aria-labelledby="document-import-title"
      >
        <div className="document-import-icon">
          <DocumentIcon size={23} />
        </div>

        <div className="document-import-content">
          <h2 id="document-import-title">Add a document</h2>

          <p className="document-import-description">
            Select a PDF, Word document, text file or Markdown file.
            Kosha will create a private managed copy for future
            extraction and retrieval.
          </p>

          <div
            className="document-format-list"
            aria-label="Supported document formats"
          >
            <span>PDF</span>
            <span>DOCX</span>
            <span>TXT</span>
            <span>MD</span>
          </div>

          <div className="document-import-actions">
            <button
              type="button"
              className="document-import-button"
              onClick={() => void handleImport()}
              disabled={!coreReady || isImporting}
            >
              {isImporting ? (
                <span className="document-button-spinner" />
              ) : (
                <UploadIcon />
              )}

              <span>
                {isImporting ? "Importing..." : "Choose a document"}
              </span>
            </button>

            <span className="document-size-hint">
              Up to 100 MiB per document
            </span>
          </div>

          {!coreReady && (
            <div
              className="document-feedback is-info"
              role="status"
            >
              Kosha Core is not ready yet. Document import will be
              available when the local service starts.
            </div>
          )}

          {feedback && (
            <div
              className={`document-feedback is-${feedback.kind}`}
              role="status"
              aria-live="polite"
            >
              <span className="document-feedback-dot" />
              <span>{feedback.message}</span>
            </div>
          )}
        </div>
      </section>

      <section
        className="document-library-section"
        aria-labelledby="document-library-title"
      >
        <div className="document-library-heading">
          <div>
            <div className="document-library-eyebrow">
              YOUR COLLECTION
            </div>

            <div className="document-library-title-row">
              <h2 id="document-library-title">Your documents</h2>

              <span className="document-count">
                {totalDocuments}
              </span>
            </div>

            <p className="document-library-description">
              Your imported documents, stored on this device.
            </p>
          </div>

          <button
            type="button"
            className="document-refresh-button"
            onClick={() => void loadDocuments()}
            disabled={!coreReady || isLoadingDocuments}
            aria-label="Refresh document library"
            title="Refresh document library"
          >
            <RefreshIcon />
            <span>
              {isLoadingDocuments ? "Refreshing..." : "Refresh"}
            </span>
          </button>
        </div>

        {libraryError && documents.length > 0 && (
          <div
            className="document-library-error"
            role="alert"
          >
            {libraryError}
          </div>
        )}

        {isLoadingDocuments && documents.length > 0 && (
          <div
            className="document-library-loading"
            role="status"
            aria-live="polite"
          >
            <span className="document-loading-spinner" />
            Refreshing your library...
          </div>
        )}

        {renderLibraryContent()}
      </section>

      <div className="document-privacy-note">
        <span className="document-privacy-icon">
          <LockIcon />
        </span>

        <div>
          <strong>Your documents stay local</strong>

          <p>
            Kosha does not upload imported files to an external service.
            The original file is not modified or deleted.
          </p>
        </div>
      </div>
    </section>
  );
}

export default DocumentImportPanel;