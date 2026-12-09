import {
    Children,
    isValidElement,
    useState,
    type ReactElement,
    type ReactNode,
} from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";
import "./MarkdownMessage.css";

type CodeElementProps = {
    className?: string;
    children?: ReactNode;
};

type CodeBlockProps = {
    children?: ReactNode;
};

type CopyState = "idle" | "copied" | "error";

function extractText(value: ReactNode): string {
    if (typeof value === "string" || typeof value === "number") {
        return String(value);
    }

    if (Array.isArray(value)) {
        return value.map(extractText).join("");
    }

    return "";
}

function copyWithFallback(value: string): void {
    const textarea = document.createElement("textarea");

    textarea.value = value;
    textarea.setAttribute("readonly", "");
    textarea.style.position = "fixed";
    textarea.style.top = "0";
    textarea.style.left = "-9999px";
    textarea.style.opacity = "0";

    document.body.appendChild(textarea);

    try {
        textarea.focus();
        textarea.select();

        const copied = document.execCommand("copy");

        if (!copied) {
            throw new Error("Clipboard copy was rejected.");
        }
    } finally {
        textarea.remove();
    }
}

function CodeBlock({ children }: CodeBlockProps) {
    const [copyState, setCopyState] = useState<CopyState>("idle");

    const codeElement = Children.toArray(children).find(
        (child): child is ReactElement<CodeElementProps> =>
            isValidElement<CodeElementProps>(child),
    );

    const codeContent = codeElement?.props.children ?? children;

    const languageClass = codeElement?.props.className
        ?.split(/\s+/)
        .find((value) => value.startsWith("language-"));

    const language = languageClass
        ? languageClass.slice("language-".length)
        : "code";

    const code = extractText(codeContent).replace(/\n$/, "");

    async function copyCode(): Promise<void> {
        setCopyState("idle");

        try {
            if (navigator.clipboard?.writeText) {
                try {
                    await navigator.clipboard.writeText(code);
                } catch {
                    copyWithFallback(code);
                }
            } else {
                copyWithFallback(code);
            }

            setCopyState("copied");
        } catch {
            setCopyState("error");
        }
    }

    const copyLabel =
        copyState === "copied"
            ? "Copied"
            : copyState === "error"
                ? "Copy failed"
                : "Copy code";

    return (
        <div className="markdown-code-block">
            <div className="markdown-code-header">
                <span className="markdown-code-language">
                    {language}
                </span>

                <button
                    type="button"
                    className="markdown-code-copy"
                    onClick={() => void copyCode()}
                    disabled={!code}
                    aria-label={`Copy ${language} code`}
                >
                    <svg
                        viewBox="0 0 24 24"
                        aria-hidden="true"
                    >
                        {copyState === "copied" ? (
                            <path d="m5 12 4 4L19 6" />
                        ) : (
                            <>
                                <rect
                                    x="8"
                                    y="8"
                                    width="12"
                                    height="12"
                                    rx="2"
                                />
                                <path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3" />
                            </>
                        )}
                    </svg>

                    {copyLabel}
                </button>
            </div>

            <pre className="markdown-code-content">
                <code>{code}</code>
            </pre>

            <span
                className="markdown-code-copy-status"
                role="status"
                aria-live="polite"
            >
                {copyState === "copied"
                    ? "Code copied to clipboard."
                    : copyState === "error"
                        ? "Unable to copy. Select the code to copy it manually."
                        : ""}
            </span>
        </div>
    );
}

const markdownComponents: Components = {
    pre({ children }) {
        return <CodeBlock>{children}</CodeBlock>;
    },

    code({ children, className }) {
        return (
            <code
                className={[
                    "markdown-inline-code",
                    className,
                ]
                    .filter(Boolean)
                    .join(" ")}
            >
                {children}
            </code>
        );
    },

    table({ children }) {
        return (
            <div className="markdown-table-scroll">
                <table>{children}</table>
            </div>
        );
    },

    img({ alt }) {
        return (
            <span
                className="markdown-image-placeholder"
                role="note"
            >
                [Image omitted: {alt || "external image"}]
            </span>
        );
    },
};

type MarkdownMessageProps = {
    content: string;
};

export function MarkdownMessage({
    content,
}: MarkdownMessageProps) {
    return (
        <div className="markdown-message">
            <ReactMarkdown
                remarkPlugins={[remarkGfm]}
                rehypePlugins={[rehypeSanitize]}
                components={markdownComponents}
                skipHtml
            >
                {content}
            </ReactMarkdown>
        </div>
    );
}