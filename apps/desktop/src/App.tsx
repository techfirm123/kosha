import {
  useEffect,
  useState,
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { invoke } from "@tauri-apps/api/core";
import "./App.css";

type ThemePreference = "system" | "dark" | "light";

type CoreStatus = {
  state: "ready" | "starting" | "unavailable";
  detail: string | null;
};

type AppConfiguration = {
  schemaVersion: number;
  appearance: {
    theme: ThemePreference;
  };
};

type NavItem = {
  id: string;
  label: string;
  icon: IconName;
  description: string;
};

type IconName =
  | "layers"
  | "sparkles"
  | "messages"
  | "book"
  | "folder"
  | "compass"
  | "code"
  | "check"
  | "bot"
  | "file"
  | "settings"
  | "arrow-up"
  | "lock"
  | "arrow-right"
  | "plus"
  | "sun"
  | "moon"
  | "monitor";

const navigationGroups: {
  label: string;
  items: NavItem[];
}[] = [
  {
    label: "WORKSPACE",
    items: [
      {
        id: "desk",
        label: "Intelligence Desk",
        icon: "sparkles",
        description:
          "Your central space for thinking, exploring ideas and working with Kosha.",
      },
      {
        id: "conversations",
        label: "Conversations",
        icon: "messages",
        description:
          "Your conversations and ongoing interactions with Kosha.",
      },
      {
        id: "knowledge",
        label: "Knowledge",
        icon: "book",
        description:
          "Your personal information, documents, memories and connected knowledge.",
      },
      {
        id: "projects",
        label: "Project Spaces",
        icon: "folder",
        description:
          "Organize context, conversations, documents and work around your projects.",
      },
      {
        id: "research",
        label: "Research",
        icon: "compass",
        description:
          "Investigate topics, evaluate evidence and develop structured findings.",
      },
      {
        id: "developer",
        label: "Developer Intelligence",
        icon: "code",
        description:
          "Understand repositories, investigate errors and work with software projects.",
      },
    ],
  },
  {
    label: "PERSONAL",
    items: [
      {
        id: "tasks",
        label: "Tasks",
        icon: "check",
        description:
          "Manage personal responsibilities, priorities and plans.",
      },
      {
        id: "agents",
        label: "AI Workforce",
        icon: "bot",
        description:
          "Coordinate specialized assistants and approved AI workflows.",
      },
      {
        id: "creation",
        label: "Creation Studio",
        icon: "file",
        description:
          "Create documents, reports, presentations and other useful artifacts.",
      },
    ],
  },
];

const quickActions = [
  {
    icon: "sparkles" as const,
    title: "Explore an idea",
    description: "Think through something new.",
    prompt:
      "Help me explore an idea. Ask me questions and help me develop it.",
  },
  {
    icon: "book" as const,
    title: "Understand something",
    description: "Learn about a complex topic.",
    prompt:
      "Help me understand a complex topic. Explain it clearly and progressively.",
  },
  {
    icon: "compass" as const,
    title: "Think through a decision",
    description: "Compare options and trade-offs.",
    prompt:
      "Help me think through an important decision, including its options and trade-offs.",
  },
];

const iconPaths: Record<IconName, ReactNode> = {
  layers: (
    <>
      <path d="m12 3 9 5-9 5-9-5 9-5Z" />
      <path d="m3 12 9 5 9-5" />
      <path d="m3 16 9 5 9-5" />
    </>
  ),

  sparkles: (
    <>
      <path d="m12 3 1.9 5.8L20 11l-6.1 2.2L12 19l-1.9-5.8L4 11l6.1-2.2L12 3Z" />
      <path d="m19 14 1.2 2.8L23 18l-2.8 1.2L19 22l-1.2-2.8L15 18l2.8-1.2L19 14Z" />
    </>
  ),

  messages: (
    <path d="M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7a8.4 8.4 0 0 1-.9-3.8A8.5 8.5 0 0 1 8.7 3.9a8.4 8.4 0 0 1 3.8-.9h.5a8.5 8.5 0 0 1 8 8v.5Z" />
  ),

  book: (
    <>
      <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" />
      <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2Z" />
      <path d="M8 7h8M8 11h7" />
    </>
  ),

  folder: (
    <path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z" />
  ),

  compass: (
    <>
      <circle cx="12" cy="12" r="10" />
      <path d="m16.2 7.8-2.5 5.9-5.9 2.5 2.5-5.9 5.9-2.5Z" />
    </>
  ),

  code: <path d="m8 8-5 4 5 4M16 8l5 4-5 4M14 4l-4 16" />,

  check: (
    <>
      <rect x="3" y="3" width="18" height="18" rx="3" />
      <path d="m8 12 3 3 5-6" />
    </>
  ),

  bot: (
    <>
      <rect x="3" y="8" width="18" height="13" rx="3" />
      <path d="M12 3v5M8 13h.01M16 13h.01M9 17h6" />
      <path d="M8 3h8" />
    </>
  ),

  file: (
    <>
      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z" />
      <path d="M14 2v6h6M8 13h8M8 17h8" />
    </>
  ),

  settings: (
    <>
      <circle cx="12" cy="12" r="3" />
      <path d="m19.4 15 .1.1a1.7 1.7 0 0 1-2.4 2.4l-.1-.1a1.7 1.7 0 0 0-2.9 1.2v.2a1.7 1.7 0 0 1-3.4 0v-.2a1.7 1.7 0 0 0-2.9-1.2l-.1.1a1.7 1.7 0 0 1-2.4-2.4l.1-.1a1.7 1.7 0 0 0-1.2-2.9H4a1.7 1.7 0 0 1 0-3.4h.2a1.7 1.7 0 0 0 1.2-2.9l-.1-.1a1.7 1.7 0 0 1 2.4-2.4l.1.1a1.7 1.7 0 0 0 2.9-1.2V2a1.7 1.7 0 0 1 3.4 0v.2a1.7 1.7 0 0 0 2.9 1.2l.1-.1a1.7 1.7 0 0 1 2.4 2.4l-.1.1a1.7 1.7 0 0 0 1.2 2.9h.2a1.7 1.7 0 0 1 0 3.4h-.2a1.7 1.7 0 0 0-1.2 2.9Z" />
    </>
  ),

  "arrow-up": <path d="M12 19V5M5 12l7-7 7 7" />,

  lock: (
    <>
      <rect x="4" y="10" width="16" height="11" rx="2" />
      <path d="M8 10V7a4 4 0 1 1 8 0v3M12 14v3" />
    </>
  ),

  "arrow-right": <path d="M5 12h14M13 6l6 6-6 6" />,

  plus: <path d="M12 5v14M5 12h14" />,

  sun: (
    <>
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2v2M12 20v2M4.93 4.93l1.42 1.42M17.65 17.65l1.42 1.42M2 12h2M20 12h2M4.93 19.07l1.42-1.42M17.65 6.35l1.42-1.42" />
    </>
  ),

  moon: (
    <path d="M20.985 12.486a9 9 0 1 1-9.473-9.472c.405-.022.617.46.402.803a6.5 6.5 0 0 0 8.268 8.268c.344-.215.825-.003.803.401Z" />
  ),

  monitor: (
    <>
      <rect x="3" y="3" width="18" height="14" rx="2" />
      <path d="M8 21h8M12 17v4" />
    </>
  ),
};

function Icon({
  name,
  size = 18,
}: {
  name: IconName;
  size?: number;
}) {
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
      {iconPaths[name]}
    </svg>
  );
}

function App() {
  const [activeId, setActiveId] = useState("desk");
  const [draft, setDraft] = useState("");
  const [notice, setNotice] = useState("");

  const [coreStatus, setCoreStatus] = useState<CoreStatus>({
    state: "starting",
    detail: null,
  });

  const [themePreference, setThemePreference] =
    useState<ThemePreference>("dark");

  const [resolvedTheme, setResolvedTheme] =
    useState<"dark" | "light">("dark");

  const [configurationStatus, setConfigurationStatus] =
    useState<string | null>(null);

  const [isConfigurationLoaded, setIsConfigurationLoaded] =
    useState(false);

  const [isSavingTheme, setIsSavingTheme] = useState(false);

  // --------------------------------------------------
  // Kosha Core status
  // --------------------------------------------------

  useEffect(() => {
    let active = true;

    async function refreshCoreStatus() {
      try {
        const status = await invoke<CoreStatus>("core_status");

        if (active) {
          setCoreStatus(status);
        }
      } catch (error) {
        if (active) {
          setCoreStatus({
            state: "unavailable",
            detail: String(error),
          });
        }
      }
    }

    void refreshCoreStatus();

    const intervalId = window.setInterval(
      () => void refreshCoreStatus(),
      4000,
    );

    return () => {
      active = false;
      window.clearInterval(intervalId);
    };
  }, []);

  // --------------------------------------------------
  // Load personal configuration
  // --------------------------------------------------

  useEffect(() => {
    let active = true;

    async function loadConfiguration() {
      try {
        const configuration =
          await invoke<AppConfiguration>("get_configuration");

        if (active) {
          setThemePreference(configuration.appearance.theme);
          setConfigurationStatus(null);
        }
      } catch (error) {
        if (active) {
          setConfigurationStatus(
            `Unable to load appearance settings: ${String(error)}`,
          );
        }
      } finally {
        if (active) {
          setIsConfigurationLoaded(true);
        }
      }
    }

    void loadConfiguration();

    return () => {
      active = false;
    };
  }, []);

  // --------------------------------------------------
  // Resolve appearance theme
  // --------------------------------------------------

  useEffect(() => {
    const media = window.matchMedia(
      "(prefers-color-scheme: dark)",
    );

    function applyTheme() {
      if (themePreference === "system") {
        setResolvedTheme(media.matches ? "dark" : "light");
      } else {
        setResolvedTheme(themePreference);
      }
    }

    applyTheme();

    media.addEventListener("change", applyTheme);

    return () => {
      media.removeEventListener("change", applyTheme);
    };
  }, [themePreference]);

  // --------------------------------------------------
  // Navigation
  // --------------------------------------------------

  const allNavigationItems = navigationGroups.flatMap(
    (group) => group.items,
  );

  const activeItem =
    allNavigationItems.find((item) => item.id === activeId) ??
    ({
      id: "settings",
      label: "Settings",
      icon: "settings",
      description: "Configure your personal Kosha environment.",
    } satisfies NavItem);

  const isIntelligenceDesk = activeId === "desk";
  const isSettingsPage = activeId === "settings";

  // --------------------------------------------------
  // Derived status
  // --------------------------------------------------

  const coreLabel =
    coreStatus.state === "ready"
      ? "Core ready"
      : coreStatus.state === "starting"
        ? "Core starting"
        : "Core unavailable";

  const coreDotColor =
    coreStatus.state === "ready"
      ? "#62bd8a"
      : coreStatus.state === "starting"
        ? "#c49d5f"
        : "#c77979";

  const configurationFeedback =
    configurationStatus ??
    (!isConfigurationLoaded
      ? "Loading appearance preferences..."
      : isSavingTheme
        ? "Saving appearance preference..."
        : "Changes are saved automatically to this Kosha installation.");

  // --------------------------------------------------
  // Event handlers
  // --------------------------------------------------

  function selectNavigation(id: string) {
    setActiveId(id);
    setNotice("");
  }

  function choosePrompt(prompt: string) {
    setDraft(prompt);
    setNotice("");
  }

  async function changeTheme(theme: ThemePreference) {
    if (
      theme === themePreference ||
      isSavingTheme ||
      !isConfigurationLoaded
    ) {
      return;
    }

    setIsSavingTheme(true);
    setConfigurationStatus(null);

    try {
      const updated = await invoke<AppConfiguration>(
        "set_theme",
        { theme },
      );

      // Apply the new appearance only after persistence succeeds.
      setThemePreference(updated.appearance.theme);
      setConfigurationStatus("Appearance preference saved.");
    } catch (error) {
      setConfigurationStatus(
        `Unable to save appearance settings: ${String(error)}`,
      );
    } finally {
      setIsSavingTheme(false);
    }
  }

  function submitPrompt(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (!draft.trim()) {
      return;
    }

    if (coreStatus.state !== "ready") {
      setNotice(
        "Kosha Core is not ready. Your message has not been sent.",
      );
      return;
    }

    setNotice(
      "Kosha Core is connected, but conversational inference has not been implemented yet. Your message has not been sent.",
    );
  }

  function handleComposerKeyDown(
    event: KeyboardEvent<HTMLTextAreaElement>,
  ) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      event.currentTarget.form?.requestSubmit();
    }
  }

  // --------------------------------------------------
  // Render
  // --------------------------------------------------

  return (
    <div className="app-shell" data-theme={resolvedTheme}>
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">
            <Icon name="layers" size={23} />
          </div>

          <div className="brand-copy">
            <span className="brand-name">kosha</span>
            <span className="brand-caption">
              PERSONAL INTELLIGENCE
            </span>
          </div>
        </div>

        <button
          type="button"
          className="new-conversation-button"
          onClick={() => selectNavigation("desk")}
        >
          <Icon name="plus" size={17} />
          <span>New conversation</span>
          <span className="shortcut">⌘ K</span>
        </button>

        <nav className="navigation" aria-label="Main navigation">
          {navigationGroups.map((group) => (
            <div className="nav-group" key={group.label}>
              <div className="nav-section-label">
                {group.label}
              </div>

              {group.items.map((item) => (
                <button
                  type="button"
                  key={item.id}
                  className={`nav-item ${
                    activeId === item.id ? "is-active" : ""
                  }`}
                  onClick={() => selectNavigation(item.id)}
                  aria-current={
                    activeId === item.id ? "page" : undefined
                  }
                >
                  <Icon name={item.icon} size={18} />
                  <span>{item.label}</span>

                  {item.id === "desk" && (
                    <span className="active-indicator" />
                  )}
                </button>
              ))}
            </div>
          ))}
        </nav>

        <div className="sidebar-bottom">
          <button
            type="button"
            className={`nav-item settings-link ${
              isSettingsPage ? "is-active" : ""
            }`}
            onClick={() => selectNavigation("settings")}
            aria-current={isSettingsPage ? "page" : undefined}
          >
            <Icon name="settings" size={18} />
            <span>Settings</span>
          </button>

          <div className="sidebar-divider" />

          <div className="instance-card">
            <div className="instance-avatar">K</div>

            <div className="instance-copy">
              <span className="instance-title">
                Personal workspace
              </span>
              <span className="instance-subtitle">
                Local instance
              </span>
            </div>

            <span className="instance-dot" />
          </div>
        </div>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <div className="breadcrumb">
            <span className="breadcrumb-root">Workspace</span>
            <span className="breadcrumb-separator">/</span>
            <span className="breadcrumb-current">
              {activeItem.label}
            </span>
          </div>

          <div className="topbar-right">
            <div
              className="connection-status"
              title={coreStatus.detail ?? "Kosha Core status"}
              aria-live="polite"
            >
              <span
                className="connection-indicator"
                style={{
                  background: coreDotColor,
                  boxShadow: `0 0 8px ${coreDotColor}55`,
                }}
              />
              <span>{coreLabel}</span>
            </div>

            <div className="topbar-divider" />

            <div
              className="profile-avatar"
              title="Personal workspace"
            >
              K
            </div>
          </div>
        </header>

        <div className="content-area">
          {isIntelligenceDesk ? (
            // --------------------------------------------------
            // Intelligence Desk
            // --------------------------------------------------
            <section className="desk-content">
              <div className="welcome-section">
                <div className="eyebrow">
                  <span className="eyebrow-line" />
                  YOUR PERSONAL INTELLIGENCE
                </div>

                <h1>
                  A clearer space
                  <br />
                  <span>to think.</span>
                </h1>

                <p className="welcome-description">
                  Bring your questions, ideas and ambitions.
                  <br className="desktop-break" />
                  Let's work through them together.
                </p>
              </div>

              <section
                className="composer-section"
                aria-label="Start a conversation"
              >
                <form className="composer" onSubmit={submitPrompt}>
                  <textarea
                    value={draft}
                    onChange={(event) => {
                      setDraft(event.currentTarget.value);
                      setNotice("");
                    }}
                    onKeyDown={handleComposerKeyDown}
                    placeholder="What would you like to think through?"
                    rows={3}
                    aria-label="Message Kosha"
                  />

                  <div className="composer-footer">
                    <div className="composer-context">
                      <span className="context-icon">
                        <Icon name="lock" size={13} />
                      </span>

                      <span>Personal context</span>
                      <span className="context-separator">·</span>
                      <span className="local-label">Local-first</span>
                    </div>

                    <div className="composer-actions">
                      <span className="keyboard-hint">
                        <kbd>↵</kbd> to send
                      </span>

                      <button
                        type="submit"
                        className="send-button"
                        disabled={!draft.trim()}
                        aria-label="Send message"
                        title="Send message"
                      >
                        <Icon name="arrow-up" size={19} />
                      </button>
                    </div>
                  </div>
                </form>

                {notice && (
                  <div className="notice" role="status">
                    <span className="notice-dot" />
                    <span>{notice}</span>
                  </div>
                )}
              </section>

              <section className="quick-start-section">
                <div className="section-heading">
                  <span className="section-title">
                    A few ways to begin
                  </span>

                  <span className="section-subtitle">
                    Start with what is on your mind
                  </span>
                </div>

                <div className="quick-action-grid">
                  {quickActions.map((action) => (
                    <button
                      type="button"
                      className="quick-action"
                      key={action.title}
                      onClick={() => choosePrompt(action.prompt)}
                    >
                      <span className="quick-action-icon">
                        <Icon name={action.icon} size={19} />
                      </span>

                      <span className="quick-action-copy">
                        <span className="quick-action-title">
                          {action.title}
                        </span>

                        <span className="quick-action-description">
                          {action.description}
                        </span>
                      </span>

                      <span className="quick-action-arrow">
                        <Icon name="arrow-right" size={16} />
                      </span>
                    </button>
                  ))}
                </div>
              </section>

              <section className="principles-section">
                <div className="principle-card">
                  <span className="principle-icon">
                    <Icon name="lock" size={17} />
                  </span>

                  <div>
                    <span className="principle-title">
                      Private by design
                    </span>

                    <span className="principle-description">
                      Your environment, your information, your control.
                    </span>
                  </div>
                </div>

                <div className="principle-card">
                  <span className="principle-icon">
                    <Icon name="layers" size={17} />
                  </span>

                  <div>
                    <span className="principle-title">
                      One connected workspace
                    </span>

                    <span className="principle-description">
                      Knowledge, projects and intelligence in one place.
                    </span>
                  </div>
                </div>
              </section>

              <footer className="desk-footer">
                <span>KOSHA</span>
                <span className="footer-separator">·</span>
                <span>
                  YOUR KNOWLEDGE. YOUR INTELLIGENCE. YOUR SPACE.
                </span>
              </footer>
            </section>
          ) : isSettingsPage ? (
            // --------------------------------------------------
            // Settings
            // --------------------------------------------------
            <section className="settings-page">
              <div className="settings-heading">
                <div className="eyebrow">
                  <span className="eyebrow-line" />
                  PERSONALIZE YOUR WORKSPACE
                </div>

                <h1>Settings</h1>

                <p>
                  Make Kosha feel like your own. Your preferences
                  are stored locally on this device.
                </p>
              </div>

              <section className="settings-section">
                <div className="settings-section-heading">
                  <div>
                    <span className="settings-section-title">
                      Appearance
                    </span>

                    <span className="settings-section-description">
                      Choose how Kosha looks on this device.
                    </span>
                  </div>

                  <span className="settings-section-icon">
                    <Icon name="sun" size={19} />
                  </span>
                </div>

                <div className="theme-option-grid">
                  <button
                    type="button"
                    className={`theme-option ${
                      themePreference === "dark" ? "is-selected" : ""
                    }`}
                    onClick={() => void changeTheme("dark")}
                    disabled={
                      isSavingTheme || !isConfigurationLoaded
                    }
                    aria-pressed={themePreference === "dark"}
                  >
                    <span className="theme-option-visual theme-preview-dark">
                      <span className="theme-preview-sidebar" />
                      <span className="theme-preview-content">
                        <span />
                        <span />
                        <span />
                      </span>
                    </span>

                    <span className="theme-option-details">
                      <span className="theme-option-title">
                        <Icon name="moon" size={15} />
                        Dark
                      </span>

                      <span className="theme-option-description">
                        A focused, dark workspace.
                      </span>
                    </span>

                    {themePreference === "dark" && (
                      <span className="theme-selected-indicator">
                        <Icon name="check" size={13} />
                      </span>
                    )}
                  </button>

                  <button
                    type="button"
                    className={`theme-option ${
                      themePreference === "light" ? "is-selected" : ""
                    }`}
                    onClick={() => void changeTheme("light")}
                    disabled={
                      isSavingTheme || !isConfigurationLoaded
                    }
                    aria-pressed={themePreference === "light"}
                  >
                    <span className="theme-option-visual theme-preview-light">
                      <span className="theme-preview-sidebar" />
                      <span className="theme-preview-content">
                        <span />
                        <span />
                        <span />
                      </span>
                    </span>

                    <span className="theme-option-details">
                      <span className="theme-option-title">
                        <Icon name="sun" size={15} />
                        Light
                      </span>

                      <span className="theme-option-description">
                        A bright, light workspace.
                      </span>
                    </span>

                    {themePreference === "light" && (
                      <span className="theme-selected-indicator">
                        <Icon name="check" size={13} />
                      </span>
                    )}
                  </button>

                  <button
                    type="button"
                    className={`theme-option ${
                      themePreference === "system" ? "is-selected" : ""
                    }`}
                    onClick={() => void changeTheme("system")}
                    disabled={
                      isSavingTheme || !isConfigurationLoaded
                    }
                    aria-pressed={themePreference === "system"}
                  >
                    <span className="theme-option-visual theme-preview-system">
                      <span className="theme-preview-sidebar" />
                      <span className="theme-preview-content">
                        <span />
                        <span />
                        <span />
                      </span>
                    </span>

                    <span className="theme-option-details">
                      <span className="theme-option-title">
                        <Icon name="monitor" size={15} />
                        System
                      </span>

                      <span className="theme-option-description">
                        Follow your operating system.
                      </span>
                    </span>

                    {themePreference === "system" && (
                      <span className="theme-selected-indicator">
                        <Icon name="check" size={13} />
                      </span>
                    )}
                  </button>
                </div>

                <div
                  className="settings-feedback"
                  role="status"
                  aria-live="polite"
                >
                  {configurationFeedback}
                </div>

                <div className="settings-current-theme">
                  <span className="current-theme-dot" />

                  Currently using{" "}
                  <strong>
                    {resolvedTheme === "dark" ? "Dark" : "Light"}
                  </strong>{" "}
                  appearance
                </div>
              </section>

              <div className="settings-privacy-note">
                <span className="principle-icon">
                  <Icon name="lock" size={17} />
                </span>

                <div>
                  <span className="principle-title">
                    Your preferences stay yours
                  </span>

                  <span className="principle-description">
                    Appearance settings are saved locally and are not
                    sent to an external service.
                  </span>
                </div>
              </div>
            </section>
          ) : (
            // --------------------------------------------------
            // Planned workspace pages
            // --------------------------------------------------
            <section className="placeholder-page">
              <div className="placeholder-icon">
                <Icon name={activeItem.icon} size={27} />
              </div>

              <div className="eyebrow">
                <span className="eyebrow-line" />
                KOSHA WORKSPACE
              </div>

              <h1>{activeItem.label}</h1>

              <p className="placeholder-description">
                {activeItem.description}
              </p>

              <div className="placeholder-status">
                <span className="placeholder-status-icon">
                  <Icon name="layers" size={17} />
                </span>

                <div>
                  <span className="placeholder-status-title">
                    Part of the Kosha foundation
                  </span>

                  <span className="placeholder-status-description">
                    This capability will be introduced through a future
                    validated implementation slice.
                  </span>
                </div>
              </div>

              <button
                type="button"
                className="back-to-desk-button"
                onClick={() => selectNavigation("desk")}
              >
                Return to Intelligence Desk
                <Icon name="arrow-right" size={16} />
              </button>
            </section>
          )}
        </div>
      </main>
    </div>
  );
}

export default App;