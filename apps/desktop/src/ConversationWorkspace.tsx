import {
    useEffect,
    useRef,
    useState,
    type FormEvent,
    type KeyboardEvent,
} from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { MarkdownMessage } from "./MarkdownMessage";
import "./ConversationWorkspace.css";

type CoreApiResponse<T> = {
    statusCode: number;
    payload: T;
};

type RuntimeError = {
    code: string;
    message: string;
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

type ConversationSummary = {
    id: string;
    title: string;
    created_at: string;
    updated_at: string;
    archived_at: string | null;
    archived: boolean;
    message_count: number;
    last_message_at: string | null;
};

type ConversationListPayload = {
    items: ConversationSummary[];
    total: number;
    limit: number;
    offset: number;
};

type ConversationMessage = {
    id: string;
    conversation_id: string;
    sequence: number;
    role: "system" | "user" | "assistant" | "tool";
    content: string;
    status: "pending" | "streaming" | "completed" | "failed" | "cancelled";
    provider: string | null;
    model: string | null;
    error_code: string | null;
    created_at: string;
    updated_at: string;
    finished_at: string | null;
};

type MessageListPayload = {
    items: ConversationMessage[];
    next_before_sequence: number | null;
};

type ConversationStreamEvent = {
    type: string;
    conversation_id?: string;
    user_message?: ConversationMessage;
    assistant_message?: ConversationMessage;
    message_id?: string;
    content?: string;
    message?: ConversationMessage | null;
    done_reason?: string | null;
    error?: RuntimeError;
    statusCode?: number;
    payload?: unknown;
};

type ConversationStreamEnvelope = {
    requestId: string;
    event: ConversationStreamEvent;
};

type ConversationWorkspaceProps = {
    coreReady: boolean;
    onOpenSettings: () => void;
};

const STREAM_EVENT_NAME = "conversation-stream-event";

const quickPrompts = [
    {
        title: "Explore an idea",
        description: "Develop a thought or possibility.",
        prompt:
            "Help me explore an idea. Ask me questions and help me develop it.",
    },
    {
        title: "Understand something",
        description: "Learn a complex topic progressively.",
        prompt:
            "Help me understand a complex topic. Explain it clearly and progressively.",
    },
    {
        title: "Think through a decision",
        description: "Compare options and trade-offs.",
        prompt:
            "Help me think through an important decision, including its options and trade-offs.",
    },
];

function apiErrorMessage(
    result: CoreApiResponse<unknown>,
    fallback: string,
): string {
    if (result.statusCode >= 200 && result.statusCode < 300) {
        return fallback;
    }

    const payload = result.payload as {
        detail?: {
            message?: string;
        };
        error?: {
            message?: string;
        };
        message?: string;
    };

    return (
        payload?.detail?.message ??
        payload?.error?.message ??
        payload?.message ??
        fallback
    );
}

function formatConversationDate(value: string | null): string {
    if (!value) {
        return "No messages yet";
    }

    const date = new Date(value);

    if (Number.isNaN(date.getTime())) {
        return "Recently";
    }

    const now = new Date();
    const sameDay = date.toDateString() === now.toDateString();

    if (sameDay) {
        return date.toLocaleTimeString([], {
            hour: "numeric",
            minute: "2-digit",
        });
    }

    return date.toLocaleDateString([], {
        month: "short",
        day: "numeric",
    });
}

function formatMessageTime(value: string): string {
    const date = new Date(value);

    if (Number.isNaN(date.getTime())) {
        return "";
    }

    return date.toLocaleTimeString([], {
        hour: "numeric",
        minute: "2-digit",
    });
}

function streamErrorMessage(event: ConversationStreamEvent): string {
    const payload = event.payload as {
        detail?: {
            message?: string;
        };
    } | undefined;

    return (
        event.error?.message ??
        payload?.detail?.message ??
        "Kosha could not complete this conversation request."
    );
}

function replaceMessage(
    messages: ConversationMessage[],
    updated: ConversationMessage,
): ConversationMessage[] {
    const exists = messages.some((message) => message.id === updated.id);

    if (!exists) {
        return [...messages, updated];
    }

    return messages.map((message) =>
        message.id === updated.id ? updated : message,
    );
}

export function ConversationWorkspace({
    coreReady,
    onOpenSettings,
}: ConversationWorkspaceProps) {
    const [conversations, setConversations] = useState<ConversationSummary[]>([]);
    const [selectedConversationId, setSelectedConversationId] =
        useState<string | null>(null);

    const [messages, setMessages] = useState<ConversationMessage[]>([]);
    const [models, setModels] = useState<AiModel[]>([]);
    const [selectedModel, setSelectedModel] = useState("");

    const [draft, setDraft] = useState("");
    const [notice, setNotice] = useState<string | null>(null);
    const [modelsError, setModelsError] = useState<string | null>(null);

    const [isLoadingConversations, setIsLoadingConversations] = useState(false);
    const [isLoadingMessages, setIsLoadingMessages] = useState(false);
    const [isLoadingModels, setIsLoadingModels] = useState(false);
    const [isStreaming, setIsStreaming] = useState(false);
    const [isCancelling, setIsCancelling] = useState(false);

    const activeRequestIdRef = useRef<string | null>(null);
    const activeAssistantMessageIdRef = useRef<string | null>(null);
    const activeUnlistenRef = useRef<(() => void) | null>(null);
    const messageScrollRef = useRef<HTMLDivElement | null>(null);
    const composerRef = useRef<HTMLTextAreaElement | null>(null);

    const selectedConversation =
        conversations.find((item) => item.id === selectedConversationId) ?? null;

    const hasModels = models.length > 0;

    async function refreshConversations(): Promise<void> {
        if (!coreReady) {
            return;
        }

        setIsLoadingConversations(true);

        try {
            const result = await invoke<CoreApiResponse<ConversationListPayload>>(
                "list_conversations",
            );

            if (result.statusCode < 200 || result.statusCode >= 300) {
                throw new Error(
                    apiErrorMessage(result, "Unable to retrieve conversations."),
                );
            }

            setConversations(result.payload.items ?? []);
        } catch (error) {
            setNotice(`Unable to load conversations: ${String(error)}`);
        } finally {
            setIsLoadingConversations(false);
        }
    }

    async function refreshModels(): Promise<void> {
        if (!coreReady) {
            return;
        }

        setIsLoadingModels(true);
        setModelsError(null);

        try {
            const result = await invoke<CoreApiResponse<ModelsPayload>>(
                "get_ai_models",
            );

            const payload = result.payload;

            if (
                result.statusCode < 200 ||
                result.statusCode >= 300 ||
                payload.error
            ) {
                throw new Error(
                    payload.error?.message ??
                    apiErrorMessage(result, "Unable to retrieve local models."),
                );
            }

            const availableModels = payload.models ?? [];

            setModels(availableModels);

            setSelectedModel((current) => {
                if (availableModels.some((model) => model.name === current)) {
                    return current;
                }

                return availableModels[0]?.name ?? "";
            });
        } catch (error) {
            setModels([]);
            setSelectedModel("");
            setModelsError(String(error));
        } finally {
            setIsLoadingModels(false);
        }
    }

    async function loadConversationMessages(
        conversationId: string,
    ): Promise<void> {
        if (!coreReady) {
            return;
        }

        setIsLoadingMessages(true);
        setMessages([]);
        setNotice(null);

        try {
            const result = await invoke<CoreApiResponse<MessageListPayload>>(
                "list_conversation_messages",
                {
                    conversationId,
                },
            );

            if (result.statusCode < 200 || result.statusCode >= 300) {
                throw new Error(
                    apiErrorMessage(result, "Unable to load conversation messages."),
                );
            }

            setMessages(result.payload.items ?? []);
            setSelectedConversationId(conversationId);
        } catch (error) {
            setNotice(`Unable to load conversation: ${String(error)}`);
        } finally {
            setIsLoadingMessages(false);
        }
    }

    useEffect(() => {
        if (!coreReady) {
            setConversations([]);
            setModels([]);
            setSelectedModel("");
            setModelsError(null);
            return;
        }

        let active = true;

        async function loadWorkspace() {
            setIsLoadingConversations(true);
            setIsLoadingModels(true);

            const [conversationResult, modelResult] = await Promise.allSettled([
                invoke<CoreApiResponse<ConversationListPayload>>("list_conversations"),
                invoke<CoreApiResponse<ModelsPayload>>("get_ai_models"),
            ]);

            if (!active) {
                return;
            }

            if (conversationResult.status === "fulfilled") {
                const result = conversationResult.value;

                if (result.statusCode >= 200 && result.statusCode < 300) {
                    setConversations(result.payload.items ?? []);
                } else {
                    setNotice(
                        apiErrorMessage(result, "Unable to retrieve conversations."),
                    );
                }
            } else {
                setNotice(
                    `Unable to load conversations: ${String(conversationResult.reason)}`,
                );
            }

            if (modelResult.status === "fulfilled") {
                const result = modelResult.value;
                const payload = result.payload;

                if (
                    result.statusCode >= 200 &&
                    result.statusCode < 300 &&
                    !payload.error
                ) {
                    const availableModels = payload.models ?? [];

                    setModels(availableModels);
                    setSelectedModel(availableModels[0]?.name ?? "");
                    setModelsError(null);
                } else {
                    setModels([]);
                    setSelectedModel("");
                    setModelsError(
                        payload.error?.message ??
                        apiErrorMessage(result, "Unable to retrieve local models."),
                    );
                }
            } else {
                setModels([]);
                setSelectedModel("");
                setModelsError(String(modelResult.reason));
            }

            setIsLoadingConversations(false);
            setIsLoadingModels(false);
        }

        void loadWorkspace();

        return () => {
            active = false;
        };
    }, [coreReady]);

    useEffect(() => {
        const element = messageScrollRef.current;

        if (!element) {
            return;
        }

        const reducedMotion = window.matchMedia(
            "(prefers-reduced-motion: reduce)",
        ).matches;

        element.scrollTo({
            top: element.scrollHeight,
            behavior: reducedMotion ? "auto" : "smooth",
        });
    }, [messages, isStreaming]);

    useEffect(() => {
        return () => {
            const requestId = activeRequestIdRef.current;

            activeUnlistenRef.current?.();
            activeUnlistenRef.current = null;

            if (requestId) {
                void invoke("cancel_conversation_stream", {
                    requestId,
                }).catch(() => undefined);
            }
        };
    }, []);

    function releaseStream(requestId: string): void {
        if (activeRequestIdRef.current !== requestId) {
            return;
        }

        activeUnlistenRef.current?.();
        activeUnlistenRef.current = null;
        activeRequestIdRef.current = null;
        activeAssistantMessageIdRef.current = null;

        setIsStreaming(false);
        setIsCancelling(false);
    }

    function startNewConversation(): void {
        if (isStreaming) {
            return;
        }

        setSelectedConversationId(null);
        setMessages([]);
        setDraft("");
        setNotice(null);
        composerRef.current?.focus();
    }

    async function selectConversation(
        conversationId: string,
    ): Promise<void> {
        if (
            isStreaming ||
            isLoadingMessages ||
            conversationId === selectedConversationId
        ) {
            return;
        }

        await loadConversationMessages(conversationId);
    }

    async function createConversation(): Promise<ConversationSummary> {
        const result = await invoke<CoreApiResponse<ConversationSummary>>(
            "create_conversation",
        );

        if (result.statusCode < 200 || result.statusCode >= 300) {
            throw new Error(
                apiErrorMessage(result, "Unable to create a conversation."),
            );
        }

        return result.payload;
    }

    async function renameConversation(
        conversationId: string,
        title: string,
    ): Promise<void> {
        const result = await invoke<CoreApiResponse<ConversationSummary>>(
            "rename_conversation",
            {
                conversationId,
                title,
            },
        );

        if (result.statusCode < 200 || result.statusCode >= 300) {
            throw new Error(
                apiErrorMessage(result, "Unable to rename the conversation."),
            );
        }

        setConversations((current) =>
            current.map((conversation) =>
                conversation.id === conversationId
                    ? result.payload
                    : conversation,
            ),
        );
    }

    async function sendMessage(event: FormEvent<HTMLFormElement>): Promise<void> {
        event.preventDefault();

        const content = draft.trim();

        if (!content || isStreaming) {
            return;
        }

        if (!coreReady) {
            setNotice("Kosha Core is not ready. Your message has not been sent.");
            return;
        }

        if (!selectedModel) {
            setNotice("Select an installed local model before sending a message.");
            return;
        }

        setNotice(null);

        let conversationId = selectedConversationId;

        try {
            if (!conversationId) {
                const created = await createConversation();

                conversationId = created.id;
                setSelectedConversationId(created.id);
                setMessages([]);
                setConversations((current) => [
                    created,
                    ...current.filter((item) => item.id !== created.id),
                ]);
            }

            const isFirstMessage = messages.length === 0;

            if (isFirstMessage) {
                const compactTitle = content.replace(/\s+/g, " ").trim();
                const titleCharacters = Array.from(compactTitle);
                const title =
                    titleCharacters.length > 72
                        ? `${titleCharacters.slice(0, 71).join("")}…`
                        : compactTitle;

                try {
                    await renameConversation(conversationId, title);
                } catch {
                    setNotice("The message will be sent, but the conversation title could not be updated.");
                }
            }

            const requestId = crypto.randomUUID();

            setDraft("");
            setIsStreaming(true);
            setIsCancelling(false);
            activeRequestIdRef.current = requestId;
            activeAssistantMessageIdRef.current = null;

            const unlisten = await listen<ConversationStreamEnvelope>(
                STREAM_EVENT_NAME,
                (event) => {
                    const envelope = event.payload;

                    if (envelope.requestId !== requestId) {
                        return;
                    }

                    const streamEvent = envelope.event;

                    if (streamEvent.type === "started") {
                        if (
                            streamEvent.user_message &&
                            streamEvent.assistant_message
                        ) {
                            activeAssistantMessageIdRef.current =
                                streamEvent.assistant_message.id;

                            setMessages((current) => [
                                ...current,
                                streamEvent.user_message!,
                                streamEvent.assistant_message!,
                            ]);
                        }

                        return;
                    }

                    if (streamEvent.type === "delta") {
                        const messageId =
                            streamEvent.message_id ??
                            activeAssistantMessageIdRef.current;

                        if (!messageId || !streamEvent.content) {
                            return;
                        }

                        setMessages((current) =>
                            current.map((message) =>
                                message.id === messageId
                                    ? {
                                        ...message,
                                        content: message.content + streamEvent.content,
                                        status: "streaming",
                                    }
                                    : message,
                            ),
                        );

                        return;
                    }

                    if (streamEvent.type === "completed") {
                        if (streamEvent.message) {
                            setMessages((current) =>
                                replaceMessage(current, streamEvent.message!),
                            );
                        }

                        releaseStream(requestId);
                        void refreshConversations();
                        return;
                    }

                    if (streamEvent.type === "error") {
                        if (streamEvent.message) {
                            setMessages((current) =>
                                replaceMessage(current, streamEvent.message!),
                            );
                        }

                        setNotice(
                            streamEvent.error?.message ??
                            "The model could not complete this response.",
                        );

                        releaseStream(requestId);
                        void refreshConversations();
                        return;
                    }

                    if (streamEvent.type === "cancelled") {
                        const messageId = activeAssistantMessageIdRef.current;

                        if (messageId) {
                            setMessages((current) =>
                                current.map((message) =>
                                    message.id === messageId
                                        ? {
                                            ...message,
                                            status: "cancelled",
                                            finished_at: new Date().toISOString(),
                                        }
                                        : message,
                                ),
                            );
                        }

                        setNotice("Response generation cancelled.");
                        releaseStream(requestId);
                        void refreshConversations();
                        return;
                    }

                    if (streamEvent.type === "bridge_error") {
                        const message = streamErrorMessage(streamEvent);

                        releaseStream(requestId);
                        void refreshConversations();
                        void loadConversationMessages(conversationId!);
                        setNotice(message);
                    }
                },
            );

            activeUnlistenRef.current = unlisten;

            const startedRequestId = await invoke<string>(
                "start_conversation_stream",
                {
                    requestId,
                    conversationId,
                    content,
                    model: selectedModel,
                },
            );

            if (startedRequestId !== requestId) {
                throw new Error("Kosha returned an unexpected stream identifier.");
            }
        } catch (error) {
            const requestId = activeRequestIdRef.current;

            if (requestId) {
                releaseStream(requestId);
            }

            setDraft(content);
            setNotice(String(error));
        }
    }

    async function cancelStream(): Promise<void> {
        const requestId = activeRequestIdRef.current;

        if (!requestId || isCancelling) {
            return;
        }

        setIsCancelling(true);

        try {
            await invoke("cancel_conversation_stream", {
                requestId,
            });
        } catch (error) {
            setIsCancelling(false);
            setNotice(`Unable to cancel the response: ${String(error)}`);
        }
    }

    function handleComposerKeyDown(
        event: KeyboardEvent<HTMLTextAreaElement>,
    ): void {
        if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            event.currentTarget.form?.requestSubmit();
        }
    }

    const activeConversationTitle =
        selectedConversation?.title ?? "New conversation";

    const canSend =
        Boolean(draft.trim()) &&
        coreReady &&
        hasModels &&
        !isStreaming &&
        !isLoadingMessages;

    return (
        <section className="conversation-workspace">
            <aside className="conversation-history">
                <div className="conversation-history-heading">
                    <div>
                        <span className="conversation-eyebrow">YOUR SPACE</span>
                        <h2>Conversations</h2>
                    </div>

                    <button
                        type="button"
                        className="history-new-button"
                        onClick={startNewConversation}
                        disabled={isStreaming}
                        aria-label="Start a new conversation"
                        title="New conversation"
                    >
                        <svg viewBox="0 0 24 24" aria-hidden="true">
                            <path d="M12 5v14M5 12h14" />
                        </svg>
                    </button>
                </div>

                <div className="conversation-history-caption">
                    Your saved conversations stay on this device.
                </div>

                <div className="conversation-history-list">
                    {isLoadingConversations ? (
                        <div className="history-empty-state">
                            <span className="loading-indicator" />
                            Loading conversations...
                        </div>
                    ) : conversations.length === 0 ? (
                        <div className="history-empty-state">
                            <span className="history-empty-icon">
                                <svg viewBox="0 0 24 24" aria-hidden="true">
                                    <path d="M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7a8.4 8.4 0 0 1-.9-3.8A8.5 8.5 0 0 1 8.7 3.9a8.4 8.4 0 0 1 3.8-.9h.5a8.5 8.5 0 0 1 8 8v.5Z" />
                                </svg>
                            </span>
                            <span>No conversations yet</span>
                            <small>Your chats will appear here.</small>
                        </div>
                    ) : (
                        conversations.map((conversation) => (
                            <button
                                type="button"
                                className={`conversation-history-item ${selectedConversationId === conversation.id
                                    ? "is-selected"
                                    : ""
                                    }`}
                                key={conversation.id}
                                onClick={() => void selectConversation(conversation.id)}
                                disabled={isStreaming || isLoadingMessages}
                                aria-current={
                                    selectedConversationId === conversation.id
                                        ? "page"
                                        : undefined
                                }
                            >
                                <span className="history-item-icon">
                                    <svg viewBox="0 0 24 24" aria-hidden="true">
                                        <path d="M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7a8.4 8.4 0 0 1-.9-3.8A8.5 8.5 0 0 1 8.7 3.9a8.4 8.4 0 0 1 3.8-.9h.5a8.5 8.5 0 0 1 8 8v.5Z" />
                                    </svg>
                                </span>

                                <span className="history-item-copy">
                                    <span className="history-item-title">
                                        {conversation.title}
                                    </span>
                                    <span className="history-item-meta">
                                        {conversation.message_count}{" "}
                                        {conversation.message_count === 1 ? "message" : "messages"}
                                        <span>·</span>
                                        {formatConversationDate(
                                            conversation.last_message_at ??
                                            conversation.updated_at,
                                        )}
                                    </span>
                                </span>
                            </button>
                        ))
                    )}
                </div>

                <div className="conversation-history-footer">
                    <span className="history-footer-dot" />
                    <span>Private local workspace</span>
                </div>
            </aside>

            <main className="conversation-stage">
                <header className="conversation-stage-header">
                    <div className="conversation-stage-title">
                        <span className="conversation-eyebrow">
                            {selectedConversation ? "CONVERSATION" : "PERSONAL INTELLIGENCE"}
                        </span>
                        <h1>{activeConversationTitle}</h1>
                        <p>
                            {selectedConversation
                                ? "Continue where you left off."
                                : "A thoughtful space for your questions, ideas and decisions."}
                        </p>
                    </div>

                    <div className="conversation-model-picker">
                        <label htmlFor="conversation-model">LOCAL MODEL</label>
                        <select
                            id="conversation-model"
                            value={selectedModel}
                            onChange={(event) => setSelectedModel(event.currentTarget.value)}
                            disabled={!hasModels || isLoadingModels || isStreaming}
                        >
                            {models.length === 0 ? (
                                <option value="">
                                    {isLoadingModels ? "Checking models..." : "No model available"}
                                </option>
                            ) : (
                                models.map((model) => (
                                    <option value={model.name} key={model.name}>
                                        {model.name}
                                    </option>
                                ))
                            )}
                        </select>
                    </div>
                </header>

                {modelsError && !hasModels && (
                    <div className="workspace-inline-warning" role="status">
                        <div>
                            <strong>Local AI runtime unavailable</strong>
                            <span>{modelsError}</span>
                        </div>
                        <button type="button" onClick={() => void refreshModels()}>
                            Retry
                        </button>
                    </div>
                )}

                {!modelsError && !isLoadingModels && !hasModels && coreReady && (
                    <div className="workspace-inline-warning" role="status">
                        <div>
                            <strong>No local models installed</strong>
                            <span>
                                Install a model with Ollama, then refresh the model list in
                                Settings.
                            </span>
                        </div>
                        <button type="button" onClick={onOpenSettings}>
                            Open Settings
                        </button>
                    </div>
                )}

                {!coreReady && (
                    <div className="workspace-inline-warning" role="status">
                        <div>
                            <strong>Waiting for Kosha Core</strong>
                            <span>
                                Your local intelligence engine must be ready before you can chat.
                            </span>
                        </div>
                    </div>
                )}

                <div className="conversation-message-area" ref={messageScrollRef}>
                    {isLoadingMessages ? (
                        <div className="conversation-loading">
                            <span className="loading-indicator" />
                            Loading conversation history...
                        </div>
                    ) : messages.length > 0 ? (
                        <div className="conversation-thread">
                            {messages.map((message) => {
                                const isUser = message.role === "user";
                                const isAssistant = message.role === "assistant";

                                if (!isUser && !isAssistant) {
                                    return null;
                                }

                                return (
                                    <article
                                        className={`conversation-message ${isUser ? "is-user" : "is-assistant"
                                            }`}
                                        key={message.id}
                                    >
                                        {!isUser && (
                                            <div className="message-avatar" aria-hidden="true">
                                                K
                                            </div>
                                        )}

                                        <div className="message-body">
                                            <div className="message-meta">
                                                <strong>{isUser ? "You" : "Kosha"}</strong>
                                                <span>{formatMessageTime(message.created_at)}</span>
                                                {message.model && isAssistant && (
                                                    <span className="message-model">
                                                        {message.model}
                                                    </span>
                                                )}
                                            </div>

                                            <div className="message-content">
                                                {message.content ? (
                                                    <MarkdownMessage content={message.content} />
                                                ) : message.status === "streaming" ||
                                                  message.status === "pending" ? (
                                                    "Thinking..."
                                                ) : null}
                                            </div>

                                            {message.status === "failed" && (
                                                <span className="message-status is-failed">
                                                    Response failed
                                                </span>
                                            )}

                                            {message.status === "cancelled" && (
                                                <span className="message-status">
                                                    Response cancelled
                                                </span>
                                            )}

                                            {(message.status === "pending" ||
                                                message.status === "streaming") &&
                                                !isStreaming && (
                                                    <span className="message-status">
                                                        Generation was interrupted
                                                    </span>
                                                )}
                                        </div>

                                        {isUser && (
                                            <div className="message-avatar user-avatar" aria-hidden="true">
                                                Y
                                            </div>
                                        )}
                                    </article>
                                );
                            })}

                            {isStreaming && (
                                <div className="streaming-indicator" role="status">
                                    <span className="loading-indicator" />
                                    <span>Kosha is responding</span>
                                </div>
                            )}
                        </div>
                    ) : (
                        <div className="conversation-welcome">
                            <div className="conversation-welcome-mark">
                                <svg viewBox="0 0 24 24" aria-hidden="true">
                                    <path d="m12 3 1.9 5.8L20 11l-6.1 2.2L12 19l-1.9-5.8L4 11l6.1-2.2L12 3Z" />
                                    <path d="m19 14 1.2 2.8L23 18l-2.8 1.2L19 22l-1.2-2.8L15 18l2.8-1.2L19 14Z" />
                                </svg>
                            </div>

                            <span className="conversation-eyebrow">
                                YOUR PERSONAL INTELLIGENCE
                            </span>

                            <h2>
                                A clearer space
                                <br />
                                <span>to think.</span>
                            </h2>

                            <p>
                                Bring a question, an idea or a decision.
                                <br />
                                We can work through it together.
                            </p>

                            <div className="conversation-prompt-grid">
                                {quickPrompts.map((item) => (
                                    <button
                                        type="button"
                                        className="conversation-prompt"
                                        key={item.title}
                                        onClick={() => {
                                            setDraft(item.prompt);
                                            composerRef.current?.focus();
                                        }}
                                        disabled={isStreaming}
                                    >
                                        <strong>{item.title}</strong>
                                        <span>{item.description}</span>
                                        <span className="prompt-arrow" aria-hidden="true">
                                            ↗
                                        </span>
                                    </button>
                                ))}
                            </div>
                        </div>
                    )}
                </div>

                <form className="conversation-composer" onSubmit={sendMessage}>
                    <textarea
                        ref={composerRef}
                        value={draft}
                        onChange={(event) => setDraft(event.currentTarget.value)}
                        onKeyDown={handleComposerKeyDown}
                        placeholder={
                            selectedConversation
                                ? "Continue the conversation..."
                                : "What would you like to think through?"
                        }
                        rows={3}
                        aria-label="Message Kosha"
                        disabled={!coreReady || !hasModels || isStreaming}
                    />

                    <div className="conversation-composer-footer">
                        <div className="composer-local-context">
                            <span className="context-lock" aria-hidden="true">
                                <svg viewBox="0 0 24 24">
                                    <rect x="4" y="10" width="16" height="11" rx="2" />
                                    <path d="M8 10V7a4 4 0 1 1 8 0v3" />
                                </svg>
                            </span>
                            <span>Local-first</span>
                            <span className="composer-context-separator">·</span>
                            <span>
                                {selectedModel || "No model selected"}
                            </span>
                        </div>

                        <div className="conversation-composer-actions">
                            {isStreaming ? (
                                <button
                                    type="button"
                                    className="cancel-response-button"
                                    onClick={() => void cancelStream()}
                                    disabled={isCancelling}
                                >
                                    {isCancelling ? "Stopping..." : "Stop response"}
                                </button>
                            ) : (
                                <>
                                    <span className="composer-key-hint">
                                        <kbd>↵</kbd> to send
                                    </span>
                                    <button
                                        type="submit"
                                        className="conversation-send-button"
                                        disabled={!canSend}
                                        aria-label="Send message"
                                        title="Send message"
                                    >
                                        <svg viewBox="0 0 24 24" aria-hidden="true">
                                            <path d="M12 19V5M5 12l7-7 7 7" />
                                        </svg>
                                    </button>
                                </>
                            )}
                        </div>
                    </div>
                </form>

                {notice && (
                    <div className="conversation-notice" role="status" aria-live="polite">
                        <span className="notice-indicator" />
                        <span>{notice}</span>
                        <button
                            type="button"
                            onClick={() => setNotice(null)}
                            aria-label="Dismiss message"
                        >
                            ×
                        </button>
                    </div>
                )}

                <footer className="conversation-stage-footer">
                    <span>
                        Responses are generated by your selected local model.
                    </span>
                    <span>YOUR KNOWLEDGE. YOUR INTELLIGENCE. YOUR SPACE.</span>
                </footer>
            </main>
        </section>
    );
}