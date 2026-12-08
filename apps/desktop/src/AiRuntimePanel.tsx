import { useCallback, useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import "./AiRuntimePanel.css";

type CoreApiResponse<T> = {
  statusCode: number;
  payload: T;
};

type RuntimeError = {
  code: string;
  message: string;
};

type RuntimeStatus = {
  provider: string;
  state: "available" | "unavailable";
  version: string | null;
  error: RuntimeError | null;
};

type AiModel = {
  name: string;
  size_bytes: number;
  modified_at: string | null;
  digest: string | null;
  format: string | null;
  family: string | null;
  parameter_size: string | null;
  quantization_level: string | null;
};

type ModelsPayload = {
  provider: string;
  models: AiModel[];
  error: RuntimeError | null;
};

type AiRuntimePanelProps = {
  coreReady: boolean;
};

function formatBytes(bytes: number): string {
  if (bytes <= 0) {
    return "Unknown size";
  }

  const gib = bytes / 1024 ** 3;

  if (gib >= 1) {
    return `${gib.toFixed(1)} GB`;
  }

  return `${(bytes / 1024 ** 2).toFixed(0)} MB`;
}

function formatTimestamp(timestamp: string | null): string {
  if (!timestamp) {
    return "Not available";
  }

  const date = new Date(timestamp);

  if (Number.isNaN(date.getTime())) {
    return "Not available";
  }

  return date.toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

export function AiRuntimePanel({ coreReady }: AiRuntimePanelProps) {
  const [runtime, setRuntime] = useState<RuntimeStatus | null>(null);
  const [models, setModels] = useState<AiModel[]>([]);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [requestError, setRequestError] = useState<string | null>(null);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [lastCheckedAt, setLastCheckedAt] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    if (!coreReady) {
      setRequestError(
        "Kosha Core is not ready. Wait for it to start, then refresh.",
      );
      return;
    }

    setIsRefreshing(true);
    setRequestError(null);
    setModelsError(null);

    const [runtimeResult, modelsResult] = await Promise.allSettled([
      invoke<CoreApiResponse<RuntimeStatus>>("get_ai_runtime"),
      invoke<CoreApiResponse<ModelsPayload>>("get_ai_models"),
    ]);

    if (runtimeResult.status === "fulfilled") {
      setRuntime(runtimeResult.value.payload);
    } else {
      setRuntime(null);
      setRequestError(
        "Kosha could not retrieve the Ollama runtime status. Check that Kosha Core is running and try again.",
      );
    }

    if (modelsResult.status === "fulfilled") {
      const payload = modelsResult.value.payload;
      setModels(payload.models ?? []);
      setModelsError(payload.error?.message ?? null);
    } else {
      setModels([]);
      setModelsError(
        "Kosha could not retrieve the installed model list.",
      );
    }

    setLastCheckedAt(new Date().toISOString());
    setIsRefreshing(false);
  }, [coreReady]);

  useEffect(() => {
    if (coreReady) {
      void refresh();
    }
  }, [coreReady, refresh]);

  const runtimeAvailable = runtime?.state === "available";

  const statusLabel = !coreReady
    ? "Kosha Core unavailable"
    : isRefreshing && !runtime
      ? "Checking runtime"
      : runtimeAvailable
        ? "Connected"
        : runtime
          ? "Not running"
          : "Not checked";

  const statusClass = !coreReady
    ? "is-unavailable"
    : runtimeAvailable
      ? "is-available"
      : runtime
        ? "is-unavailable"
        : "is-unknown";

  return (
    <section className="ai-runtime-panel" aria-labelledby="ai-runtime-title">
      <div className="ai-runtime-heading">
        <div className="ai-runtime-heading-copy">
          <span className="ai-runtime-eyebrow">
            LOCAL INTELLIGENCE
          </span>

          <h2 id="ai-runtime-title">AI Runtime</h2>

          <p>
            Manage the connection between Kosha and your local AI
            environment.
          </p>
        </div>

        <div className="ai-runtime-heading-icon" aria-hidden="true">
          <svg
            width="21"
            height="21"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.7"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <rect x="4" y="7" width="16" height="13" rx="3" />
            <path d="M12 3v4M9 13h.01M15 13h.01M9 17h6" />
          </svg>
        </div>
      </div>

      <div className="ai-runtime-provider">
        <div className="ai-runtime-provider-main">
          <div className="ai-runtime-provider-mark" aria-hidden="true">
            O
          </div>

          <div className="ai-runtime-provider-copy">
            <strong>Ollama</strong>
            <span>Local model runtime</span>
          </div>
        </div>

        <div
          className={`ai-runtime-status ${statusClass}`}
          role="status"
          aria-live="polite"
        >
          <span className="ai-runtime-status-dot" />
          {statusLabel}
        </div>
      </div>

      {requestError && (
        <div className="ai-runtime-message is-warning" role="alert">
          {requestError}
        </div>
      )}

      {runtime && !runtimeAvailable && (
        <div className="ai-runtime-message is-warning" role="status">
          {runtime.error?.message ??
            "Ollama is not currently available. Start the local runtime and refresh."}
        </div>
      )}

      <div className="ai-runtime-details">
        <div className="ai-runtime-detail">
          <span className="ai-runtime-detail-label">
            Provider version
          </span>

          <strong>
            {runtimeAvailable
              ? runtime.version ?? "Unknown"
              : "—"}
          </strong>
        </div>

        <div className="ai-runtime-detail">
          <span className="ai-runtime-detail-label">
            Installed models
          </span>

          <strong>
            {runtimeAvailable ? models.length : "—"}
          </strong>
        </div>

        <div className="ai-runtime-detail">
          <span className="ai-runtime-detail-label">
            Last checked
          </span>

          <strong>
            {lastCheckedAt
              ? new Date(lastCheckedAt).toLocaleTimeString()
              : "Not checked"}
          </strong>
        </div>
      </div>

      <div className="ai-runtime-models">
        <div className="ai-runtime-models-heading">
          <div>
            <h3>Installed models</h3>
            <p>
              Models already available in your local Ollama installation.
            </p>
          </div>

          <button
            type="button"
            className="ai-runtime-refresh"
            onClick={() => void refresh()}
            disabled={isRefreshing || !coreReady}
          >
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
              <path d="M4 17v-5h5" />
              <path d="M5.6 9A7 7 0 0 1 18 6.5L20 12M4 12l2 5.5A7 7 0 0 0 18.4 15" />
            </svg>

            {isRefreshing ? "Checking..." : "Refresh"}
          </button>
        </div>

        {isRefreshing && !runtime ? (
          <div className="ai-runtime-empty">
            Checking your local AI runtime...
          </div>
        ) : !coreReady ? (
          <div className="ai-runtime-empty">
            Waiting for Kosha Core to become ready.
          </div>
        ) : runtime && !runtimeAvailable ? (
          <div className="ai-runtime-empty">
            <span className="ai-runtime-empty-title">
              Ollama is unavailable
            </span>

            <span>
              Install or start Ollama, then refresh this panel.
            </span>
          </div>
        ) : modelsError ? (
          <div className="ai-runtime-empty">
            {modelsError}
          </div>
        ) : runtimeAvailable && models.length === 0 ? (
          <div className="ai-runtime-empty">
            <span className="ai-runtime-empty-title">
              No models installed yet
            </span>

            <span>
              Ollama is connected. Kosha has not detected any installed
              models. Model recommendations and installation will be
              available in a later milestone.
            </span>
          </div>
        ) : models.length > 0 ? (
          <div className="ai-runtime-model-list">
            {models.map((model) => (
              <div className="ai-runtime-model" key={model.name}>
                <div className="ai-runtime-model-mark" aria-hidden="true">
                  <svg
                    width="18"
                    height="18"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.6"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <path d="M12 3 4 7.5v9L12 21l8-4.5v-9L12 3Z" />
                    <path d="m4 7.5 8 4.5 8-4.5M12 12v9" />
                  </svg>
                </div>

                <div className="ai-runtime-model-copy">
                  <strong>{model.name}</strong>

                  <span>
                    {[
                      model.family,
                      model.parameter_size,
                      model.quantization_level,
                    ]
                      .filter(Boolean)
                      .join(" · ") || "Model details unavailable"}
                  </span>

                  {model.modified_at && (
                    <span>
                      Updated {formatTimestamp(model.modified_at)}
                    </span>
                  )}
                </div>

                <div className="ai-runtime-model-size">
                  {formatBytes(model.size_bytes)}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div className="ai-runtime-empty">
            Refresh to check for installed models.
          </div>
        )}
      </div>

      <div className="ai-runtime-privacy">
        <svg
          width="15"
          height="15"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.7"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <rect x="4" y="10" width="16" height="11" rx="2" />
          <path d="M8 10V7a4 4 0 1 1 8 0v3" />
        </svg>

        <span>
          Kosha communicates with the local Ollama runtime. No model
          downloads or installations are initiated from this panel.
        </span>
      </div>
    </section>
  );
}