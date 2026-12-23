import React, { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  Loader2,
  MessageSquare,
  Mic,
  Sparkles,
  Square,
  Target,
  X,
} from "lucide-react";
import { copyToClipboard } from "../../utils/vacancy";
import type {
  HrReplyItem,
  HrReplySuggestPayload,
  HrReplySuggestResponse,
  HrReplyTone,
  SimulatorEvaluatePayload,
  SimulatorEvaluateResponse,
  SimulatorMode,
  SimulatorQuestionPayload,
  SimulatorQuestionResponse,
  SimulatorTranscribePayload,
  SimulatorTranscribeResponse,
} from "../../api/types";

export type {
  HrReplyItem,
  HrReplySuggestPayload,
  HrReplySuggestResponse,
  HrReplyTone,
  SimulatorEvaluatePayload,
  SimulatorEvaluateResponse,
  SimulatorMode,
  SimulatorQuestionPayload,
  SimulatorQuestionResponse,
  SimulatorTranscribePayload,
  SimulatorTranscribeResponse,
};

export interface InterviewSimulatorPanelProps {
  vacancyId?: number | null;
  vacancyTitle?: string;
  company?: string;
  profileId?: string;
  genderMode?: "auto" | "female" | "male" | "neutral";
  targetLanguage?: "ru" | "en";
  isExpanded?: boolean;
  onNotify?: (message: string, tone?: "info" | "success" | "error") => void;
  onRequestQuestion?: (payload: SimulatorQuestionPayload) => Promise<SimulatorQuestionResponse>;
  onEvaluateAnswer?: (payload: SimulatorEvaluatePayload) => Promise<SimulatorEvaluateResponse>;
  onSuggestHrReplies?: (payload: HrReplySuggestPayload) => Promise<HrReplySuggestResponse>;
  onTranscribeAudio?: (payload: SimulatorTranscribePayload) => Promise<SimulatorTranscribeResponse>;
}

const MODE_OPTIONS: { id: SimulatorMode; label: string }[] = [
  { id: "warmup", label: "Разминка" },
  { id: "hr", label: "HR-скрининг" },
  { id: "tech", label: "По задачам" },
  { id: "tricky", label: "Каверзный" },
];

const TOPIC_LABELS: Record<string, string> = {
  salary_negotiation: "Обсуждение вилки и условий",
  test_task: "Тестовое задание",
  call_invite: "Приглашение на созвон",
  offer: "Оффер",
  rejection: "Отказ",
  screening: "Первичный скрининг",
  general: "Общая переписка",
};

const AUDIO_MIME_CANDIDATES = [
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/mp4",
  "audio/ogg;codecs=opus",
];

function pickSupportedAudioMime(): string {
  if (typeof MediaRecorder === "undefined" || typeof MediaRecorder.isTypeSupported !== "function") {
    return "";
  }
  for (const candidate of AUDIO_MIME_CANDIDATES) {
    if (MediaRecorder.isTypeSupported(candidate)) {
      return candidate;
    }
  }
  return "";
}

function formatDuration(sec: number): string {
  const safe = Math.max(0, Math.floor(sec));
  const mins = Math.floor(safe / 60);
  const rem = safe % 60;
  return `${mins}:${rem < 10 ? "0" : ""}${rem}`;
}

function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => {
      const result = typeof reader.result === "string" ? reader.result : "";
      const commaIdx = result.indexOf(",");
      resolve(commaIdx >= 0 ? result.slice(commaIdx + 1) : result);
    };
    reader.onerror = () => reject(new Error("Не удалось прочитать аудиозапись"));
    reader.readAsDataURL(blob);
  });
}

async function postSimulatorJson<T>(url: string, body: Record<string, unknown>): Promise<T> {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const text = await resp.text();
  let data: Record<string, unknown> = {};
  if (text) {
    try {
      data = JSON.parse(text) as Record<string, unknown>;
    } catch {
      throw new Error(`Некорректный ответ сервера (HTTP ${resp.status})`);
    }
  }
  if (!resp.ok) {
    const msg = String(data.error || data.message || `Ошибка запроса (HTTP ${resp.status})`);
    throw new Error(msg);
  }
  return data as T;
}

function getScorePalette(score: number): { bg: string; border: string; color: string } {
  if (score >= 8) {
    return {
      bg: "var(--status-high-bg)",
      border: "var(--status-high-border)",
      color: "var(--status-high)",
    };
  }
  if (score >= 5) {
    return {
      bg: "var(--status-mid-bg)",
      border: "var(--status-mid-border)",
      color: "var(--status-mid)",
    };
  }
  return {
    bg: "var(--status-danger-bg)",
    border: "var(--status-danger-border)",
    color: "var(--status-danger)",
  };
}

export const InterviewSimulatorPanel: React.FC<InterviewSimulatorPanelProps> = ({
  vacancyId = null,
  vacancyTitle = "",
  company = "",
  profileId,
  genderMode,
  targetLanguage,
  isExpanded = false,
  onNotify,
  onRequestQuestion,
  onEvaluateAnswer,
  onSuggestHrReplies,
  onTranscribeAudio,
}) => {
  const [activeTab, setActiveTab] = useState<"trainer" | "hr_reply">("trainer");

  // Адаптация к ширине студии (2-колоночный режим при >= 720px или развороте)
  const panelRef = useRef<HTMLDivElement>(null);
  const [panelWidth, setPanelWidth] = useState(0);

  useEffect(() => {
    const el = panelRef.current;
    if (!el) return;
    const updateWidth = () => {
      setPanelWidth(el.getBoundingClientRect().width);
    };
    updateWidth();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", updateWidth);
      return () => window.removeEventListener("resize", updateWidth);
    }
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (entry) {
        setPanelWidth(entry.contentRect.width);
      }
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const isWide = Boolean(isExpanded) || panelWidth >= 720;
  const isCompact = !isWide && panelWidth > 0 && panelWidth < 430;

  // Состояние тренажёра вопросов
  const [mode, setMode] = useState<SimulatorMode>("warmup");
  const [history, setHistory] = useState<string[]>([]);
  const [questionData, setQuestionData] = useState<SimulatorQuestionResponse | null>(null);
  const [showCheckHint, setShowCheckHint] = useState(false);
  const [userAnswer, setUserAnswer] = useState("");
  const [evaluation, setEvaluation] = useState<SimulatorEvaluateResponse | null>(null);
  const [questionLoading, setQuestionLoading] = useState(false);
  const [evalLoading, setEvalLoading] = useState(false);
  const [trainerError, setTrainerError] = useState("");
  const [copiedImproved, setCopiedImproved] = useState(false);

  // Состояние голосового ввода
  const [recordingState, setRecordingState] = useState<"idle" | "recording" | "transcribing">("idle");
  const [recordSeconds, setRecordSeconds] = useState(0);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const timerRef = useRef<number | null>(null);
  const cancelledRecordRef = useRef(false);

  // Состояние помощника переписки с HR
  const [hrMessage, setHrMessage] = useState("");
  const [userGoal, setUserGoal] = useState("");
  const [hrResult, setHrResult] = useState<HrReplySuggestResponse | null>(null);
  const [hrLoading, setHrLoading] = useState(false);
  const [hrError, setHrError] = useState("");
  const [copiedTone, setCopiedTone] = useState<HrReplyTone | null>(null);
  const evalCardRef = useRef<HTMLDivElement>(null);
  const hrResultsRef = useRef<HTMLDivElement>(null);

  const cleanupRecordingResources = () => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => {
        try {
          track.stop();
        } catch {
          // ignore
        }
      });
      streamRef.current = null;
    }
    recorderRef.current = null;
    chunksRef.current = [];
  };

  useEffect(() => {
    return () => {
      cancelledRecordRef.current = true;
      const rec = recorderRef.current;
      if (rec && rec.state !== "inactive") {
        try {
          rec.stop();
        } catch {
          // ignore
        }
      }
      cleanupRecordingResources();
    };
  }, []);

  useEffect(() => {
    if (!isWide && evaluation && evalCardRef.current) {
      evalCardRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [evaluation, isWide]);

  useEffect(() => {
    if (!isWide && hrResult && hrResultsRef.current) {
      hrResultsRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [hrResult, isWide]);

  // Сброс тренажёра при смене выбранной вакансии
  useEffect(() => {
    if (recorderRef.current && recorderRef.current.state !== "inactive") {
      cancelledRecordRef.current = true;
      try {
        recorderRef.current.stop();
      } catch {
        // ignore
      }
    }
    cleanupRecordingResources();
    setRecordingState("idle");
    setRecordSeconds(0);
    setHistory([]);
    setQuestionData(null);
    setShowCheckHint(false);
    setUserAnswer("");
    setEvaluation(null);
    setTrainerError("");
    setCopiedImproved(false);
  }, [vacancyId]);

  const notify = (msg: string, tone: "info" | "success" | "error" = "info") => {
    if (onNotify) onNotify(msg, tone);
  };

  const inlineVacancy =
    vacancyTitle || company
      ? {
          title: vacancyTitle || undefined,
          company: company || undefined,
        }
      : undefined;

  const handleLoadQuestion = async (nextMode: SimulatorMode = mode, pushCurrent = false) => {
    setTrainerError("");
    setEvaluation(null);
    setCopiedImproved(false);
    setShowCheckHint(false);
    setQuestionLoading(true);

    const nextHistory =
      pushCurrent && questionData?.question && !history.includes(questionData.question)
        ? [...history, questionData.question]
        : history;

    const payload: SimulatorQuestionPayload = {
      vacancy_id: vacancyId ?? undefined,
      vacancy: inlineVacancy,
      profile_id: profileId,
      mode: nextMode,
      history: nextHistory,
      gender_mode: genderMode,
      target_language: targetLanguage,
    };

    try {
      const res = onRequestQuestion
        ? await onRequestQuestion(payload)
        : await postSimulatorJson<SimulatorQuestionResponse>(
            "/api/v4/interview-sim/question",
            payload as unknown as Record<string, unknown>,
          );
      setQuestionData(res);
      setHistory(nextHistory);
      if (pushCurrent) {
        setUserAnswer("");
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Не удалось подобрать вопрос";
      setTrainerError(msg);
      notify(msg, "error");
    } finally {
      setQuestionLoading(false);
    }
  };

  const handleModeSelect = (nextMode: SimulatorMode) => {
    setMode(nextMode);
    if (questionData) {
      void handleLoadQuestion(nextMode, false);
    }
  };

  const handleStartRecording = async () => {
    if (recordingState !== "idle") return;
    setTrainerError("");

    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
      const msg = "Микрофон недоступен в этом окне. Можно набрать ответ текстом.";
      setTrainerError(msg);
      notify(msg, "error");
      return;
    }

    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      const msg = "Не удалось получить доступ к микрофону. Проверьте разрешения Windows.";
      setTrainerError(msg);
      notify(msg, "error");
      return;
    }

    const chosenMime = pickSupportedAudioMime();
    let recorder: MediaRecorder;
    try {
      recorder = chosenMime
        ? new MediaRecorder(stream, { mimeType: chosenMime })
        : new MediaRecorder(stream);
    } catch {
      stream.getTracks().forEach((t) => t.stop());
      const msg = "Браузер не поддерживает запись аудио в этом режиме.";
      setTrainerError(msg);
      notify(msg, "error");
      return;
    }

    cancelledRecordRef.current = false;
    streamRef.current = stream;
    recorderRef.current = recorder;
    chunksRef.current = [];
    setRecordSeconds(0);
    setRecordingState("recording");

    recorder.ondataavailable = (evt: BlobEvent) => {
      if (evt.data && evt.data.size > 0) {
        chunksRef.current.push(evt.data);
      }
    };

    recorder.onstop = () => {
      const wasCancelled = cancelledRecordRef.current;
      const recordedChunks = [...chunksRef.current];
      const finalMime = recorder.mimeType || chosenMime || "audio/webm";
      cleanupRecordingResources();

      if (wasCancelled || recordedChunks.length === 0) {
        setRecordingState("idle");
        setRecordSeconds(0);
        return;
      }

      const audioBlob = new Blob(recordedChunks, { type: finalMime });
      void (async () => {
        setRecordingState("transcribing");
        try {
          const audioB64 = await blobToBase64(audioBlob);
          const payload: SimulatorTranscribePayload = {
            audio_b64: audioB64,
            mime_type: finalMime.split(";")[0] || "audio/webm",
            language: targetLanguage === "en" ? "en" : "ru",
          };
          const res = onTranscribeAudio
            ? await onTranscribeAudio(payload)
            : await postSimulatorJson<SimulatorTranscribeResponse>(
                "/api/v4/interview-sim/transcribe",
                payload as unknown as Record<string, unknown>,
              );
          const recognized = (res.text || "").trim();
          if (recognized) {
            setUserAnswer((prev) => {
              const base = prev.trimEnd();
              return base ? `${base} ${recognized}` : recognized;
            });
            notify(
              res.provider === "groq"
                ? "Голос распознан (Groq Whisper)"
                : "Голос распознан (Gemini)",
              "success",
            );
          } else {
            notify("Речь не распознана, попробуйте сказать чуть громче", "info");
          }
        } catch (err) {
          const msg = err instanceof Error ? err.message : "Не удалось распознать речь";
          setTrainerError(msg);
          notify(msg, "error");
        } finally {
          setRecordingState("idle");
          setRecordSeconds(0);
        }
      })();
    };

    recorder.start();
    timerRef.current = window.setInterval(() => {
      setRecordSeconds((s) => s + 1);
    }, 1000);
  };

  const handleStopRecording = () => {
    const rec = recorderRef.current;
    if (!rec || rec.state === "inactive") {
      cleanupRecordingResources();
      setRecordingState("idle");
      return;
    }
    cancelledRecordRef.current = false;
    try {
      rec.stop();
    } catch {
      cleanupRecordingResources();
      setRecordingState("idle");
    }
  };

  const handleCancelRecording = () => {
    cancelledRecordRef.current = true;
    const rec = recorderRef.current;
    if (rec && rec.state !== "inactive") {
      try {
        rec.stop();
      } catch {
        cleanupRecordingResources();
      }
    } else {
      cleanupRecordingResources();
    }
    setRecordingState("idle");
    setRecordSeconds(0);
  };

  const handleEvaluate = async () => {
    if (!questionData?.question) {
      setTrainerError("Сначала получите вопрос для тренировки.");
      return;
    }
    const cleanAns = userAnswer.trim();
    if (!cleanAns) {
      setTrainerError("Введите ваш ответ перед разбором.");
      return;
    }

    setTrainerError("");
    setEvalLoading(true);
    setCopiedImproved(false);

    const payload: SimulatorEvaluatePayload = {
      vacancy_id: vacancyId ?? undefined,
      vacancy: inlineVacancy,
      profile_id: profileId,
      mode,
      question: questionData.question,
      user_answer: cleanAns,
      gender_mode: genderMode,
      target_language: targetLanguage,
    };

    try {
      const res = onEvaluateAnswer
        ? await onEvaluateAnswer(payload)
        : await postSimulatorJson<SimulatorEvaluateResponse>(
            "/api/v4/interview-sim/evaluate",
            payload as unknown as Record<string, unknown>,
          );
      setEvaluation(res);
      notify(`Ответ разобран: ${res.score_10} из 10`, "success");
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Не удалось разобрать ответ";
      setTrainerError(msg);
      notify(msg, "error");
    } finally {
      setEvalLoading(false);
    }
  };

  const handleSuggestReplies = async () => {
    const cleanMsg = hrMessage.trim();
    if (!cleanMsg) {
      setHrError("Вставьте сообщение от рекрутера.");
      return;
    }

    setHrError("");
    setHrLoading(true);
    setCopiedTone(null);

    const payload: HrReplySuggestPayload = {
      vacancy_id: vacancyId ?? undefined,
      vacancy: inlineVacancy,
      profile_id: profileId,
      hr_message: cleanMsg,
      user_goal: userGoal.trim() || undefined,
      gender_mode: genderMode,
      target_language: targetLanguage,
    };

    try {
      const res = onSuggestHrReplies
        ? await onSuggestHrReplies(payload)
        : await postSimulatorJson<HrReplySuggestResponse>(
            "/api/v4/hr-reply/suggest",
            payload as unknown as Record<string, unknown>,
          );
      setHrResult(res);
      notify("Подготовлены 3 варианта ответа", "success");
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Не удалось подобрать ответы HR";
      setHrError(msg);
      notify(msg, "error");
    } finally {
      setHrLoading(false);
    }
  };

  const handleCopyText = async (text: string, onDone: () => void) => {
    const ok = await copyToClipboard(text);
    if (ok) {
      onDone();
      notify("Скопировано в буфер", "success");
    } else {
      notify("Не удалось скопировать", "error");
    }
  };

  const scorePalette = evaluation ? getScorePalette(evaluation.score_10) : null;
  const topicLabel = hrResult
    ? TOPIC_LABELS[hrResult.detected_topic] || hrResult.detected_topic || "Общая переписка"
    : "";

  const renderModeSelector = () => (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[12.5px] font-semibold" style={{ color: "var(--text-secondary)" }}>
          Режим вопроса
        </span>
        {(vacancyTitle || company) && (
          <span
            className="text-[11.5px] truncate max-w-[240px]"
            style={{ color: "var(--text-muted)" }}
            title={[vacancyTitle, company].filter(Boolean).join(" / ")}
          >
            {vacancyTitle || company}
          </span>
        )}
      </div>

      <div
        className={`grid ${isCompact ? "grid-cols-2" : "grid-cols-4"} gap-1 p-0.5 rounded-lg border`}
        style={{
          backgroundColor: "var(--bg-subtle)",
          borderColor: "var(--border-hairline)",
        }}
      >
        {MODE_OPTIONS.map((opt) => {
          const active = mode === opt.id;
          return (
            <button
              key={opt.id}
              type="button"
              data-sim-mode={opt.id}
              onClick={() => handleModeSelect(opt.id)}
              className="h-8 px-1.5 rounded-md text-[11.5px] leading-none whitespace-nowrap font-medium transition-all inline-flex items-center justify-center"
              style={
                active
                  ? {
                      backgroundColor: "var(--bg-surface)",
                      color: "var(--text-primary)",
                      boxShadow: "var(--shadow-card)",
                      fontWeight: 600,
                    }
                  : { color: "var(--text-secondary)" }
              }
            >
              {opt.label}
            </button>
          );
        })}
      </div>

      <p className="text-[12px] leading-snug" style={{ color: "var(--text-muted)" }}>
        Отвечайте своими словами, как на обычном созвоне - ИИ поможет спокойно упаковать ваш реальный опыт.
      </p>
    </div>
  );

  const renderQuestionCard = () => {
    if (!questionData) {
      return (
        <div
          className="rounded-xl border p-5 flex flex-col items-center text-center gap-3"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <div
            className="w-10 h-10 rounded-xl border flex items-center justify-center"
            style={{
              backgroundColor: "var(--accent-soft)",
              borderColor: "var(--accent-soft-border)",
              color: "var(--accent-soft-text)",
            }}
          >
            <Sparkles size={18} strokeWidth={1.9} />
          </div>
          <div className="space-y-1 max-w-[340px]">
            <div className="text-[14.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
              Спокойная тренировка по вакансии
            </div>
            <p className="text-[12.5px] leading-relaxed" style={{ color: "var(--text-secondary)" }}>
              Начните с мягкой разминки по вашим проектам или выберите другой режим интервью.
            </p>
          </div>
          <button
            type="button"
            data-testid="btn-sim-start-question"
            onClick={() => void handleLoadQuestion(mode, false)}
            disabled={questionLoading}
            className="btn-primary w-full h-10 px-4 rounded-xl text-[13.5px] font-semibold inline-flex items-center justify-center gap-2"
          >
            {questionLoading ? (
              <Loader2 size={15} strokeWidth={2} className="animate-spin" />
            ) : (
              <Sparkles size={15} strokeWidth={1.9} />
            )}
            <span>{questionLoading ? "Подбираем вопрос..." : "Получить вопрос"}</span>
          </button>
        </div>
      );
    }

    return (
      <div
        data-testid="sim-question-card"
        className="rounded-xl border p-3.5 space-y-2.5"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
        }}
      >
        <div className="flex items-center justify-between gap-2">
          <span
            className="text-[11.5px] font-semibold px-2 py-0.5 rounded-full border"
            style={{
              backgroundColor: "var(--accent-soft)",
              borderColor: "var(--accent-soft-border)",
              color: "var(--accent-soft-text)",
            }}
          >
            {MODE_OPTIONS.find((m) => m.id === questionData.mode)?.label || "Вопрос"}
          </span>
          <span className="text-[11.5px] tabular-nums" style={{ color: "var(--text-muted)" }}>
            Вопрос #{history.length + 1}
          </span>
        </div>

        <div
          className="text-[14px] font-semibold leading-snug"
          style={{ color: "var(--text-primary)" }}
        >
          {questionData.question}
        </div>

        <div
          className="rounded-lg border"
          style={{
            backgroundColor: "var(--bg-letter)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <button
            type="button"
            data-testid="btn-toggle-what-check"
            onClick={() => setShowCheckHint((v) => !v)}
            className="w-full px-3 py-2 text-[12.5px] font-medium flex items-center justify-between gap-2"
            style={{ color: "var(--text-secondary)" }}
          >
            <span>Что проверяют</span>
            {showCheckHint ? (
              <ChevronUp size={14} strokeWidth={2} />
            ) : (
              <ChevronDown size={14} strokeWidth={2} />
            )}
          </button>
          {showCheckHint && (
            <div
              className="px-3 pb-2.5 pt-1 border-t space-y-1.5 text-[12.5px] leading-relaxed"
              style={{
                borderColor: "var(--border-hairline)",
                color: "var(--text-secondary)",
              }}
            >
              <div>{questionData.what_they_check}</div>
              {questionData.hint && (
                <div style={{ color: "var(--text-primary)" }}>
                  <span className="font-semibold">Подсказка: </span>
                  <span>{questionData.hint}</span>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    );
  };

  const renderVoiceBar = () => {
    if (recordingState === "recording") {
      return (
        <div
          data-testid="voice-recording-bar"
          className="flex items-center justify-between gap-2 rounded-xl border px-3 py-2"
          style={{
            backgroundColor: "var(--status-danger-bg)",
            borderColor: "var(--status-danger-border)",
          }}
        >
          <div className="flex items-center gap-2 text-[12.5px] font-semibold" style={{ color: "var(--status-danger)" }}>
            <span
              className="w-2.5 h-2.5 rounded-full animate-pulse shrink-0"
              style={{ backgroundColor: "var(--status-danger)" }}
            />
            <span className="tabular-nums">Запись {formatDuration(recordSeconds)}</span>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              data-testid="btn-voice-stop"
              onClick={handleStopRecording}
              className="h-7.5 px-2.5 rounded-lg text-[12px] font-semibold text-white inline-flex items-center gap-1.5"
              style={{ backgroundColor: "var(--status-danger)" }}
            >
              <Square size={11} strokeWidth={2.4} fill="currentColor" />
              <span>Завершить запись</span>
            </button>
            <button
              type="button"
              data-testid="btn-voice-cancel"
              onClick={handleCancelRecording}
              className="h-7.5 px-2 rounded-lg border text-[12px] font-medium inline-flex items-center gap-1"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
                color: "var(--text-secondary)",
              }}
            >
              <X size={12.5} strokeWidth={2} />
              <span>Отмена</span>
            </button>
          </div>
        </div>
      );
    }

    if (recordingState === "transcribing") {
      return (
        <div
          data-testid="voice-transcribing-bar"
          className="flex items-center gap-2 rounded-xl border px-3 py-2 text-[12.5px] font-medium"
          style={{
            backgroundColor: "var(--accent-soft)",
            borderColor: "var(--accent-soft-border)",
            color: "var(--accent-soft-text)",
          }}
        >
          <Loader2 size={14} strokeWidth={2} className="animate-spin shrink-0" />
          <span>Распознаём речь...</span>
        </div>
      );
    }

    return null;
  };

  const renderAnswerComposer = () => (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <label
          htmlFor="sim-user-answer"
          className="text-[12.5px] font-semibold"
          style={{ color: "var(--text-secondary)" }}
        >
          Ваш ответ
        </label>

        {recordingState === "idle" && (
          <button
            type="button"
            data-testid="btn-voice-record"
            onClick={() => void handleStartRecording()}
            className="h-8 px-3 rounded-lg border text-[12px] font-semibold inline-flex items-center gap-1.5 transition-colors hover:opacity-90"
            style={{
              backgroundColor: "var(--accent-soft)",
              borderColor: "var(--accent-soft-border)",
              color: "var(--accent-soft-text)",
            }}
          >
            <Mic size={13.5} strokeWidth={2} />
            <span>Ответить голосом</span>
          </button>
        )}
      </div>

      {renderVoiceBar()}

      <textarea
        id="sim-user-answer"
        data-testid="sim-answer-input"
        value={userAnswer}
        onChange={(e) => setUserAnswer(e.target.value)}
        placeholder="Напишите или проговорите ответ так, как сказали бы его на обычном созвоне..."
        rows={isWide ? 6 : 4}
        className={`w-full ${isWide ? "min-h-[168px]" : "min-h-[116px]"} rounded-xl border p-3 text-[13.5px] leading-relaxed resize-y`}
        style={{
          backgroundColor: "var(--bg-letter)",
          borderColor: "var(--border-hairline)",
          color: "var(--text-primary)",
        }}
      />

      <div className="grid grid-cols-2 gap-2">
        <button
          type="button"
          data-testid="btn-sim-evaluate"
          onClick={() => void handleEvaluate()}
          disabled={evalLoading || questionLoading || recordingState !== "idle"}
          className="btn-primary h-10 px-3 rounded-xl text-[13px] font-semibold inline-flex items-center justify-center gap-1.5"
        >
          {evalLoading ? (
            <Loader2 size={14} strokeWidth={2} className="animate-spin" />
          ) : (
            <Sparkles size={14} strokeWidth={1.9} />
          )}
          <span>{evalLoading ? "Разбираем..." : "Разобрать ответ"}</span>
        </button>
        <button
          type="button"
          data-testid="btn-sim-next-question"
          onClick={() => void handleLoadQuestion(mode, true)}
          disabled={questionLoading || evalLoading}
          className="h-10 px-3 rounded-xl border text-[13px] font-semibold inline-flex items-center justify-center gap-1.5 transition-colors"
          style={{
            backgroundColor: "var(--btn-secondary-bg)",
            borderColor: "var(--border-hairline)",
            color: "var(--text-primary)",
          }}
        >
          {questionLoading ? (
            <Loader2 size={14} strokeWidth={2} className="animate-spin" />
          ) : (
            <ArrowRight size={14} strokeWidth={2} />
          )}
          <span>Следующий вопрос</span>
        </button>
      </div>
    </div>
  );

  const renderEvaluationCard = () => {
    if (!evaluation || !scorePalette) {
      if (!isWide) return null;
      return (
        <div
          className="h-full min-h-[260px] rounded-xl border p-6 flex flex-col items-center justify-center text-center gap-2.5"
          style={{
            backgroundColor: "var(--bg-letter)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <div
            className="w-10 h-10 rounded-xl border flex items-center justify-center"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
              color: "var(--text-muted)",
            }}
          >
            <Target size={18} strokeWidth={1.8} />
          </div>
          <div className="text-[14px] font-semibold" style={{ color: "var(--text-primary)" }}>
            Здесь появится разбор ответа
          </div>
          <p className="text-[12.5px] leading-relaxed max-w-[300px]" style={{ color: "var(--text-muted)" }}>
            Напишите или надиктуйте ответ слева и нажмите «Разобрать ответ». Вы увидите оценку, сильные стороны и готовую формулировку.
          </p>
        </div>
      );
    }

    return (
      <div
        ref={evalCardRef}
        data-testid="sim-eval-card"
        className="rounded-xl border p-4 space-y-3"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
        }}
      >
        <div className="flex items-center justify-between gap-2">
          <span className="text-[14px] font-semibold" style={{ color: "var(--text-primary)" }}>
            Разбор ответа
          </span>
          <span
            className="px-2.5 py-0.5 rounded-full border text-[13px] font-bold tabular-nums"
            style={{
              backgroundColor: scorePalette.bg,
              borderColor: scorePalette.border,
              color: scorePalette.color,
            }}
          >
            {evaluation.score_10} / 10
          </span>
        </div>

        {evaluation.strengths.length > 0 && (
          <div
            className="rounded-lg border p-3 space-y-1.5"
            style={{
              backgroundColor: "var(--card-pro-bg)",
              borderColor: "var(--card-pro-border)",
            }}
          >
            <div className="text-[12.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
              Сильные стороны
            </div>
            <ul className="space-y-1 text-[12.5px] leading-relaxed">
              {evaluation.strengths.map((item, idx) => (
                <li key={idx} className="flex items-start gap-2">
                  <Check
                    size={13}
                    strokeWidth={2.3}
                    className="shrink-0 mt-[3px]"
                    style={{ color: "var(--status-high)" }}
                  />
                  <span>{item}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {evaluation.gaps.length > 0 && (
          <div
            className="rounded-lg border p-3 space-y-1.5"
            style={{
              backgroundColor: "var(--card-caution-bg)",
              borderColor: "var(--card-caution-border)",
            }}
          >
            <div className="text-[12.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
              Что усилить
            </div>
            <ul className="space-y-1 text-[12.5px] leading-relaxed">
              {evaluation.gaps.map((item, idx) => (
                <li key={idx} className="flex items-start gap-2">
                  <AlertTriangle
                    size={13}
                    strokeWidth={2}
                    className="shrink-0 mt-[3px]"
                    style={{ color: "var(--status-mid)" }}
                  />
                  <span>{item}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        <div
          className="rounded-lg border p-3 space-y-2"
          style={{
            backgroundColor: "var(--bg-letter)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-[12.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
              Готовая сильная формулировка
            </span>
            <button
              type="button"
              data-testid="btn-copy-improved-answer"
              onClick={() =>
                void handleCopyText(evaluation.improved_answer, () => setCopiedImproved(true))
              }
              className="text-[12px] font-medium inline-flex items-center gap-1 hover:underline"
              style={{ color: "var(--accent-soft-text)" }}
            >
              {copiedImproved ? (
                <Check size={12.5} strokeWidth={2.3} />
              ) : (
                <Copy size={12.5} strokeWidth={2} />
              )}
              <span>{copiedImproved ? "Скопировано" : "Скопировать"}</span>
            </button>
          </div>
          <p
            className="text-[13px] leading-relaxed whitespace-pre-wrap"
            style={{ color: "var(--text-primary)" }}
          >
            {evaluation.improved_answer}
          </p>
        </div>

        {evaluation.next_tip && (
          <div className="text-[12.5px] leading-relaxed" style={{ color: "var(--text-secondary)" }}>
            <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
              Совет на следующий прогон:{" "}
            </span>
            <span>{evaluation.next_tip}</span>
          </div>
        )}
      </div>
    );
  };

  const renderHrForm = () => (
    <div className="space-y-3.5 pt-1">
      <div className="space-y-2">
        <label
          htmlFor="hr-message-input"
          className="block text-[12.5px] font-semibold"
          style={{ color: "var(--text-secondary)" }}
        >
          Вставьте сообщение от рекрутера
        </label>
        <textarea
          id="hr-message-input"
          data-testid="hr-message-input"
          value={hrMessage}
          onChange={(e) => setHrMessage(e.target.value)}
          placeholder="Например: сообщение про зарплатную вилку, тестовое задание, созвон или оффер..."
          rows={isWide ? 7 : 4}
          className={`w-full ${isWide ? "min-h-[180px]" : "min-h-[116px]"} rounded-xl border p-3 text-[13.5px] leading-relaxed resize-y`}
          style={{
            backgroundColor: "var(--bg-letter)",
            borderColor: "var(--border-hairline)",
            color: "var(--text-primary)",
          }}
        />
      </div>

      <div className="space-y-1.5">
        <label
          htmlFor="hr-goal-input"
          className="block text-[12.5px] font-semibold"
          style={{ color: "var(--text-secondary)" }}
        >
          Что вы хотите (необязательно)
        </label>
        <input
          id="hr-goal-input"
          data-testid="hr-goal-input"
          type="text"
          value={userGoal}
          onChange={(e) => setUserGoal(e.target.value)}
          placeholder="Например: уточнить вилку / вежливо отказаться от камеры"
          className="w-full h-10 rounded-xl border px-3 text-[13px]"
          style={{
            backgroundColor: "var(--bg-letter)",
            borderColor: "var(--border-hairline)",
            color: "var(--text-primary)",
          }}
        />
      </div>

      {hrError && (
        <div
          className="rounded-lg border px-3 py-2 text-[12.5px] flex items-start gap-2"
          style={{
            backgroundColor: "var(--status-danger-bg)",
            borderColor: "var(--status-danger-border)",
            color: "var(--status-danger)",
          }}
        >
          <AlertCircle size={14} strokeWidth={2} className="shrink-0 mt-0.5" />
          <span>{hrError}</span>
        </div>
      )}

      <button
        type="button"
        data-testid="btn-suggest-hr-replies"
        onClick={() => void handleSuggestReplies()}
        disabled={hrLoading}
        className="btn-primary w-full h-10.5 mt-3 mb-1 px-4 rounded-xl text-[13.5px] font-semibold inline-flex items-center justify-center gap-2"
      >
        {hrLoading ? (
          <Loader2 size={15} strokeWidth={2} className="animate-spin" />
        ) : (
          <Sparkles size={15} strokeWidth={1.9} />
        )}
        <span>{hrLoading ? "Подбираем ответы..." : "Подобрать 3 ответа"}</span>
      </button>
    </div>
  );

  const renderHrResults = () => {
    if (!hrResult) {
      if (!isWide) return null;
      return (
        <div
          className="h-full min-h-[260px] rounded-xl border p-6 flex flex-col items-center justify-center text-center gap-2.5"
          style={{
            backgroundColor: "var(--bg-letter)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <div
            className="w-10 h-10 rounded-xl border flex items-center justify-center"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
              color: "var(--text-muted)",
            }}
          >
            <MessageSquare size={18} strokeWidth={1.8} />
          </div>
          <div className="text-[14px] font-semibold" style={{ color: "var(--text-primary)" }}>
            Здесь появятся 3 варианта ответа
          </div>
          <p className="text-[12.5px] leading-relaxed max-w-[300px]" style={{ color: "var(--text-muted)" }}>
            Короткий, уверенный и с уточняющим вопросом - всё целиком на одном экране без лишнего скролла.
          </p>
        </div>
      );
    }

    return (
      <div ref={hrResultsRef} data-testid="hr-reply-results" className="space-y-2.5 pt-1">
        <div className="flex items-center justify-between gap-2">
          <span className="text-[12.5px] font-semibold" style={{ color: "var(--text-secondary)" }}>
            Тема сообщения
          </span>
          <span
            className="text-[11.5px] font-medium px-2 py-0.5 rounded-full border"
            style={{
              backgroundColor: "var(--accent-soft)",
              borderColor: "var(--accent-soft-border)",
              color: "var(--accent-soft-text)",
            }}
          >
            {topicLabel}
          </span>
        </div>

        {hrResult.red_flags.length > 0 && (
          <div
            data-testid="hr-red-flags-banner"
            className="rounded-xl border p-3 space-y-1.5"
            style={{
              backgroundColor: "var(--card-caution-bg)",
              borderColor: "var(--card-caution-border)",
            }}
          >
            <div
              className="text-[12.5px] font-semibold flex items-center gap-1.5"
              style={{ color: "var(--text-primary)" }}
            >
              <AlertTriangle
                size={14}
                strokeWidth={2}
                style={{ color: "var(--status-mid)" }}
              />
              <span>На что обратить внимание</span>
            </div>
            <ul className="space-y-1 text-[12.5px] leading-relaxed" style={{ color: "var(--text-primary)" }}>
              {hrResult.red_flags.map((flag, idx) => (
                <li key={idx}>{flag}</li>
              ))}
            </ul>
          </div>
        )}

        {hrResult.replies.map((reply) => {
          const isCopied = copiedTone === reply.tone;
          return (
            <div
              key={reply.tone}
              data-reply-tone={reply.tone}
              className="rounded-xl border p-3.5 space-y-2"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-[13px] font-semibold" style={{ color: "var(--text-primary)" }}>
                  {reply.label}
                </span>
                <button
                  type="button"
                  data-testid={`btn-copy-hr-reply-${reply.tone}`}
                  onClick={() => void handleCopyText(reply.text, () => setCopiedTone(reply.tone))}
                  className="text-[12px] font-medium inline-flex items-center gap-1 hover:underline"
                  style={{ color: "var(--accent-soft-text)" }}
                >
                  {isCopied ? (
                    <Check size={12.5} strokeWidth={2.3} />
                  ) : (
                    <Copy size={12.5} strokeWidth={2} />
                  )}
                  <span>{isCopied ? "Скопировано" : "Скопировать"}</span>
                </button>
              </div>
              <p
                className="text-[13px] leading-relaxed whitespace-pre-wrap"
                style={{ color: "var(--text-secondary)" }}
              >
                {reply.text}
              </p>
            </div>
          );
        })}
      </div>
    );
  };

  return (
    <div
      ref={panelRef}
      data-testid="interview-simulator-panel"
      data-layout={isWide ? "two-col" : "single-col"}
      className="flex-1 min-h-0 flex flex-col gap-3"
      style={{ color: "var(--text-primary)" }}
    >
      {/* Два подпереключателя без горизонтального скролла */}
      <div
        className="grid grid-cols-2 gap-1 p-0.5 rounded-lg border shrink-0"
        style={{
          backgroundColor: "var(--bg-subtle)",
          borderColor: "var(--border-hairline)",
        }}
      >
        <button
          type="button"
          data-sim-tab="trainer"
          onClick={() => setActiveTab("trainer")}
          className="h-8 px-2 rounded-md text-[12.5px] leading-none whitespace-nowrap font-medium transition-all inline-flex items-center justify-center gap-1.5"
          style={
            activeTab === "trainer"
              ? {
                  backgroundColor: "var(--bg-surface)",
                  color: "var(--accent-soft-text)",
                  boxShadow: "var(--shadow-card)",
                  fontWeight: 600,
                }
              : { color: "var(--text-secondary)" }
          }
        >
          <Target size={13.5} strokeWidth={2} />
          <span>Тренажёр вопросов</span>
        </button>
        <button
          type="button"
          data-sim-tab="hr_reply"
          onClick={() => setActiveTab("hr_reply")}
          className="h-8 px-2 rounded-md text-[12.5px] leading-none whitespace-nowrap font-medium transition-all inline-flex items-center justify-center gap-1.5"
          style={
            activeTab === "hr_reply"
              ? {
                  backgroundColor: "var(--bg-surface)",
                  color: "var(--accent-soft-text)",
                  boxShadow: "var(--shadow-card)",
                  fontWeight: 600,
                }
              : { color: "var(--text-secondary)" }
          }
        >
          <MessageSquare size={13.5} strokeWidth={2} />
          <span>Ответить HR</span>
        </button>
      </div>

      {activeTab === "trainer" ? (
        isWide ? (
          <div className="flex-1 min-h-0 grid grid-cols-2 gap-5 pt-1">
            <div className="min-h-0 overflow-y-auto visible-scroll space-y-3 pr-1 pb-2">
              {renderModeSelector()}
              {trainerError && (
                <div
                  className="rounded-lg border px-3 py-2 text-[12.5px] flex items-start gap-2"
                  style={{
                    backgroundColor: "var(--status-danger-bg)",
                    borderColor: "var(--status-danger-border)",
                    color: "var(--status-danger)",
                  }}
                >
                  <AlertCircle size={14} strokeWidth={2} className="shrink-0 mt-0.5" />
                  <span>{trainerError}</span>
                </div>
              )}
              {renderQuestionCard()}
              {questionData && renderAnswerComposer()}
            </div>
            <div className="min-h-0 overflow-y-auto visible-scroll space-y-3 pr-1 pb-2">
              {renderEvaluationCard()}
            </div>
          </div>
        ) : (
          <div className="flex-1 min-h-0 overflow-y-auto visible-scroll space-y-3 pr-0.5 pt-1 pb-4">
            {renderModeSelector()}
            {trainerError && (
              <div
                className="rounded-lg border px-3 py-2 text-[12.5px] flex items-start gap-2"
                style={{
                  backgroundColor: "var(--status-danger-bg)",
                  borderColor: "var(--status-danger-border)",
                  color: "var(--status-danger)",
                }}
              >
                <AlertCircle size={14} strokeWidth={2} className="shrink-0 mt-0.5" />
                <span>{trainerError}</span>
              </div>
            )}
            {renderQuestionCard()}
            {questionData && renderAnswerComposer()}
            {renderEvaluationCard()}
          </div>
        )
      ) : isWide ? (
        <div className="flex-1 min-h-0 grid grid-cols-2 gap-5 pt-1">
          <div className="min-h-0 overflow-y-auto visible-scroll pr-1 pb-2">
            {renderHrForm()}
          </div>
          <div className="min-h-0 overflow-y-auto visible-scroll pr-1 pb-2">
            {renderHrResults()}
          </div>
        </div>
      ) : (
        <div className="flex-1 min-h-0 overflow-y-auto visible-scroll space-y-3.5 pr-0.5 pt-1 pb-4">
          {renderHrForm()}
          {renderHrResults()}
        </div>
      )}
    </div>
  );
};
