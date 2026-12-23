import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Check,
  CheckCircle2,
  Copy,
  ExternalLink,
  FolderOpen,
  Loader2,
  Puzzle,
  RefreshCw,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import type { ClipperInstallInfoResponse, DetectedBrowser } from "../../api/types";

interface ClipperInstallModalProps {
  open: boolean;
  onClose: () => void;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

const POLL_INTERVAL_MS = 3000;
const POLL_MAX_ATTEMPTS = 20;

export const ClipperInstallModal: React.FC<ClipperInstallModalProps> = ({
  open,
  onClose,
  onNotify,
}) => {
  const [info, setInfo] = useState<ClipperInstallInfoResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [openFolder, setOpenFolder] = useState(true);
  const [launchingId, setLaunchingId] = useState<string | null>(null);
  const [launchedBrowser, setLaunchedBrowser] = useState<string | null>(null);
  const [pollingActive, setPollingActive] = useState(false);
  const [copiedPath, setCopiedPath] = useState(false);
  const [openingFolder, setOpeningFolder] = useState(false);
  const [justInstalled, setJustInstalled] = useState(false);

  const pollTimerRef = useRef<number | null>(null);
  const pollCountRef = useRef<number>(0);
  const copiedTimerRef = useRef<number | null>(null);

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    setPollingActive(false);
  }, []);

  const loadInfo = useCallback(async (opts?: { silent?: boolean }) => {
    if (opts?.silent) {
      setRefreshing(true);
    } else {
      setLoading(true);
    }
    setError("");
    try {
      const res = await api.getClipperInstallInfo();
      setInfo(res);
      return res;
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Не удалось проверить браузеры";
      setError(msg);
      return null;
    } finally {
      if (opts?.silent) {
        setRefreshing(false);
      } else {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!open) {
      stopPolling();
      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current);
        copiedTimerRef.current = null;
      }
      setLaunchedBrowser(null);
      setJustInstalled(false);
      setCopiedPath(false);
      setError("");
      return;
    }
    void loadInfo();
  }, [open, loadInfo, stopPolling]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    return () => {
      stopPolling();
      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current);
      }
    };
  }, [stopPolling]);

  const startInstallPolling = useCallback(() => {
    stopPolling();
    pollCountRef.current = 0;
    setPollingActive(true);
    pollTimerRef.current = window.setInterval(() => {
      pollCountRef.current += 1;
      void (async () => {
        try {
          const res = await api.getClipperInstallInfo();
          setInfo(res);
          if (res.any_installed) {
            stopPolling();
            setJustInstalled(true);
            onNotify("Расширение «Отклик Клиппер» установлено и готово к работе", "success");
            return;
          }
        } catch {
          // Мягко игнорируем единичный сбой опроса
        }
        if (pollCountRef.current >= POLL_MAX_ATTEMPTS) {
          stopPolling();
        }
      })();
    }, POLL_INTERVAL_MS);
  }, [onNotify, stopPolling]);

  const handleLaunchBrowser = async (browser: DetectedBrowser) => {
    setLaunchingId(browser.id);
    setError("");
    setJustInstalled(false);
    try {
      const res = await api.launchClipperInstall({
        browser_id: browser.id,
        open_folder: openFolder,
      });
      if (!res.ok) {
        setError(res.error || "Не удалось запустить браузер");
        return;
      }
      setLaunchedBrowser(res.browser_name || browser.name);
      if (res.clipboard_copied) {
        setCopiedPath(true);
        if (copiedTimerRef.current !== null) window.clearTimeout(copiedTimerRef.current);
        copiedTimerRef.current = window.setTimeout(() => setCopiedPath(false), 3000);
      }
      onNotify(`Открыта страница расширений в ${res.browser_name || browser.name}`, "success");
      startInstallPolling();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Не удалось запустить установку";
      setError(msg);
    } finally {
      setLaunchingId(null);
    }
  };

  const handleCopyPath = async () => {
    const extPath = info?.extension_path || "";
    if (!extPath) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(extPath);
      } else {
        const ta = document.createElement("textarea");
        ta.value = extPath;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      setCopiedPath(true);
      onNotify("Путь к папке extension скопирован", "success");
      if (copiedTimerRef.current !== null) window.clearTimeout(copiedTimerRef.current);
      copiedTimerRef.current = window.setTimeout(() => setCopiedPath(false), 2500);
    } catch {
      onNotify("Не удалось скопировать путь", "error");
    }
  };

  const handleOpenFolder = async () => {
    setOpeningFolder(true);
    setError("");
    try {
      const res = await api.openClipperFolder();
      if (!res.ok) {
        setError(res.error || "Не удалось открыть папку extension");
        return;
      }
      onNotify("Папка extension открыта в Проводнике", "info");
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Не удалось открыть папку extension";
      setError(msg);
    } finally {
      setOpeningFolder(false);
    }
  };

  if (!open) return null;

  const browsers = info?.browsers || [];
  const primaryBrowser = browsers.length > 0 ? browsers[0] : null;
  const secondaryBrowsers = browsers.length > 1 ? browsers.slice(1) : [];

  return (
    <div
      data-testid="modal-clipper-guide"
      className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
      style={{ backgroundColor: "var(--backdrop)" }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Установка расширения Отклик Клиппер"
        className="w-full max-w-[580px] rounded-2xl border flex flex-col overflow-hidden"
        style={{
          backgroundColor: "var(--bg-elevated)",
          borderColor: "var(--border-strong)",
          boxShadow: "var(--shadow-popover)",
        }}
      >
        <div
          className="px-6 py-4 border-b flex items-center justify-between gap-3"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <h3
            className="text-[16.5px] font-semibold flex items-center gap-2"
            style={{ color: "var(--text-primary)" }}
          >
            <Puzzle size={17} strokeWidth={1.9} style={{ color: "var(--accent-primary)" }} />
            <span>Браузерное расширение «Отклик Клиппер»</span>
          </h3>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
            style={{ color: "var(--text-muted)" }}
            aria-label="Закрыть окно установки"
          >
            <X size={16} strokeWidth={2} />
          </button>
        </div>

        <div className="p-6 space-y-4 text-[13.5px] leading-relaxed" style={{ color: "var(--text-secondary)" }}>
          {info?.any_installed ? (
            <div
              data-testid="clipper-installed-banner"
              className="rounded-xl border px-4 py-3 flex items-center justify-between gap-3"
              style={{
                backgroundColor: "var(--status-high-bg)",
                borderColor: "var(--status-high-border)",
                color: "var(--status-high)",
              }}
            >
              <div className="flex items-center gap-2.5 min-w-0">
                <CheckCircle2 size={18} strokeWidth={2.1} className="shrink-0" />
                <div className="min-w-0">
                  <div className="font-semibold text-[13.5px]">
                    {justInstalled ? "Расширение успешно установлено" : "Расширение уже установлено"}
                  </div>
                  <div className="text-[12px] opacity-90 truncate">
                    {browsers
                      .filter((b) => b.is_installed)
                      .map((b) => b.name)
                      .join(", ")}
                  </div>
                </div>
              </div>
              <button
                type="button"
                data-testid="btn-clipper-refresh-status"
                disabled={refreshing}
                onClick={() => void loadInfo({ silent: true })}
                className="btn-outline h-8 px-2.5 rounded-lg text-[12px] font-medium inline-flex items-center gap-1.5 shrink-0"
                style={{ color: "var(--text-primary)" }}
              >
                <RefreshCw size={12.5} strokeWidth={2} className={refreshing ? "animate-spin" : ""} />
                <span>Обновить статус</span>
              </button>
            </div>
          ) : (
            <p style={{ color: "var(--text-primary)" }}>
              Оценивайте вакансии на LinkedIn, hh.ru и любых сайтах в 1 клик прямо из браузера.
            </p>
          )}

          {error && (
            <div
              className="rounded-xl border px-3.5 py-2.5 text-[12.5px] flex items-start gap-2"
              style={{
                backgroundColor: "var(--status-danger-bg)",
                borderColor: "var(--status-danger-border)",
                color: "var(--status-danger)",
              }}
            >
              <AlertCircle size={15} strokeWidth={2} className="shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          {loading ? (
            <div
              className="rounded-xl border px-4 py-6 flex items-center justify-center gap-2 text-[13px]"
              style={{
                backgroundColor: "var(--bg-studio)",
                borderColor: "var(--border-hairline)",
                color: "var(--text-muted)",
              }}
            >
              <Loader2 size={15} strokeWidth={2} className="animate-spin" />
              <span>Ищем установленные браузеры...</span>
            </div>
          ) : (
            <div
              className="rounded-xl border p-4 space-y-3.5"
              style={{
                backgroundColor: "var(--bg-studio)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="text-[12.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                  Быстрая установка в 1 клик
                </div>
                {info?.extension_exists === false && (
                  <span className="text-[12px] font-medium" style={{ color: "var(--status-danger)" }}>
                    Папка extension не найдена
                  </span>
                )}
              </div>

              {primaryBrowser ? (
                <div className="space-y-2.5">
                  <button
                    type="button"
                    data-testid={`btn-clipper-install-${primaryBrowser.id}`}
                    disabled={launchingId !== null || info?.extension_exists === false}
                    onClick={() => void handleLaunchBrowser(primaryBrowser)}
                    className="btn-primary w-full h-10 px-4 rounded-xl text-[13.5px] font-semibold inline-flex items-center justify-center gap-2 disabled:opacity-60"
                  >
                    {launchingId === primaryBrowser.id ? (
                      <Loader2 size={15} strokeWidth={2.2} className="animate-spin" />
                    ) : (
                      <ExternalLink size={15} strokeWidth={2.1} />
                    )}
                    <span>
                      Установить в {primaryBrowser.name}
                      {primaryBrowser.is_default ? " (по умолчанию)" : ""}
                    </span>
                  </button>

                  {secondaryBrowsers.length > 0 && (
                    <div className="flex flex-wrap gap-2">
                      {secondaryBrowsers.map((browser) => (
                        <button
                          key={browser.id}
                          type="button"
                          data-testid={`btn-clipper-install-${browser.id}`}
                          disabled={launchingId !== null || info?.extension_exists === false}
                          onClick={() => void handleLaunchBrowser(browser)}
                          className="btn-outline h-8.5 px-3 rounded-xl text-[12.5px] font-medium inline-flex items-center gap-1.5 disabled:opacity-60"
                          style={{ color: "var(--text-primary)" }}
                        >
                          {launchingId === browser.id ? (
                            <Loader2 size={13} strokeWidth={2} className="animate-spin" />
                          ) : browser.is_installed ? (
                            <Check size={13} strokeWidth={2.4} style={{ color: "var(--status-high)" }} />
                          ) : null}
                          <span>{browser.name}</span>
                          {browser.is_installed && (
                            <span className="text-[11px]" style={{ color: "var(--status-high)" }}>
                              Установлено
                            </span>
                          )}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              ) : (
                <div className="text-[13px]" style={{ color: "var(--text-secondary)" }}>
                  Стандартные Chromium-браузеры не найдены автоматически. Используйте кнопки ниже, чтобы скопировать путь или открыть папку <code className="px-1.5 py-0.5 rounded font-mono text-[12px]" style={{ backgroundColor: "var(--bg-subtle)", color: "var(--text-primary)" }}>extension</code> и перетащить её на страницу расширений вашего браузера.
                </div>
              )}

              <label
                className="flex items-start gap-2.5 text-[12.5px] cursor-pointer select-none pt-0.5"
                style={{ color: "var(--text-secondary)" }}
              >
                <input
                  type="checkbox"
                  data-testid="chk-clipper-open-folder"
                  checked={openFolder}
                  onChange={(e) => setOpenFolder(e.target.checked)}
                  className="mt-0.5 accent-[var(--accent-primary)] cursor-pointer"
                />
                <span>
                  Открыть папку рядом (чтобы просто перетащить её мышкой в окно браузера)
                </span>
              </label>
            </div>
          )}

          {launchedBrowser && !justInstalled && (
            <div
              data-testid="clipper-launch-hint"
              className="rounded-xl border px-4 py-3 space-y-1.5 text-[12.5px]"
              style={{
                backgroundColor: "var(--card-pro-bg)",
                borderColor: "var(--card-pro-border)",
                color: "var(--text-primary)",
              }}
            >
              <div className="font-semibold flex items-center justify-between gap-2" style={{ color: "var(--status-high)" }}>
                <span>Открыли страницу расширений и скопировали путь в буфер.</span>
                {pollingActive && (
                  <span className="inline-flex items-center gap-1 text-[11.5px] font-normal shrink-0">
                    <Loader2 size={11.5} strokeWidth={2} className="animate-spin" />
                    <span>Ждём...</span>
                  </span>
                )}
              </div>
              <div style={{ color: "var(--text-secondary)" }}>
                1. Включите «Режим разработчика» справа вверху.
              </div>
              <div style={{ color: "var(--text-secondary)" }}>
                2. Перетащите выделенную папку «extension» в окно браузера (или нажмите «Загрузить распакованное» -&gt; Ctrl+V -&gt; Enter).
              </div>
            </div>
          )}

          {info?.extension_path && (
            <div className="flex items-center gap-2 text-[11.5px]" style={{ color: "var(--text-muted)" }}>
              <span className="shrink-0">Путь:</span>
              <code
                data-testid="clipper-extension-path"
                className="px-2 py-1 rounded-lg font-mono truncate flex-1 border"
                style={{
                  backgroundColor: "var(--bg-subtle)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--text-secondary)",
                }}
                title={info.extension_path}
              >
                {info.extension_path}
              </code>
              <span className="shrink-0 font-mono">127.0.0.1:{info.port}</span>
            </div>
          )}
        </div>

        <div
          className="px-6 py-3.5 border-t flex flex-wrap items-center justify-between gap-2"
          style={{
            borderColor: "var(--border-hairline)",
            backgroundColor: "var(--bg-studio)",
          }}
        >
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              data-testid="btn-clipper-copy-path"
              disabled={!info?.extension_path}
              onClick={() => void handleCopyPath()}
              className="btn-outline h-9 px-3 rounded-xl text-[12.5px] font-medium inline-flex items-center gap-1.5 disabled:opacity-60"
              style={{ color: "var(--text-primary)" }}
            >
              {copiedPath ? (
                <Check size={13.5} strokeWidth={2.3} style={{ color: "var(--status-high)" }} />
              ) : (
                <Copy size={13.5} strokeWidth={1.9} />
              )}
              <span>{copiedPath ? "Скопировано" : "Скопировать путь"}</span>
            </button>

            <button
              type="button"
              data-testid="btn-clipper-open-folder"
              disabled={openingFolder || info?.extension_exists === false}
              onClick={() => void handleOpenFolder()}
              className="btn-outline h-9 px-3 rounded-xl text-[12.5px] font-medium inline-flex items-center gap-1.5 disabled:opacity-60"
              style={{ color: "var(--text-primary)" }}
            >
              {openingFolder ? (
                <Loader2 size={13.5} strokeWidth={2} className="animate-spin" />
              ) : (
                <FolderOpen size={13.5} strokeWidth={1.9} />
              )}
              <span>Открыть папку extension</span>
            </button>
          </div>

          <button
            type="button"
            onClick={onClose}
            className="btn-outline h-9 px-4 rounded-xl text-[13px] font-medium"
            style={{ color: "var(--text-secondary)" }}
          >
            Закрыть
          </button>
        </div>
      </div>
    </div>
  );
};
