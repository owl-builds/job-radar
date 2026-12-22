import React, { useEffect, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  Check,
  Copy,
  Download,
  FilePlus2,
  Loader2,
  Plus,
  Sparkles,
  UserCheck,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import type { GenderMode, TargetLanguage } from "../../api/types";
import { copyToClipboard } from "../../utils/vacancy";
import { sanitizeUiText, saveBase64File } from "../../utils/v4";

interface ResumeFromScratchModalProps {
  profileId: string;
  initialRole?: string;
  genderMode?: GenderMode;
  targetLanguage?: TargetLanguage;
  onProfileApplied: () => Promise<void> | void;
  onClose: () => void;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

export const ResumeFromScratchModal: React.FC<ResumeFromScratchModalProps> = ({
  profileId,
  initialRole = "",
  genderMode = "auto",
  targetLanguage = "ru",
  onProfileApplied,
  onClose,
  onNotify,
}) => {
  const [step, setStep] = useState<1 | 2>(1);

  // 5 полей анкеты
  const [targetRole, setTargetRole] = useState(initialRole);
  const [experienceNotes, setExperienceNotes] = useState("");
  const [skillsText, setSkillsText] = useState("");
  const [languagesText, setLanguagesText] = useState("Русский - родной");
  const [educationText, setEducationText] = useState("");

  const [building, setBuilding] = useState(false);
  const [error, setError] = useState("");

  // Шаг 2: предпросмотр и выгрузка
  const [resumeText, setResumeText] = useState("");
  const [suggestedSkills, setSuggestedSkills] = useState<string[]>([]);
  const [applying, setApplying] = useState(false);
  const [exportingDocx, setExportingDocx] = useState(false);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !building && !applying) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose, building, applying]);

  const handleBuild = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!targetRole.trim()) {
      setError("Укажите желаемую должность.");
      return;
    }
    if (experienceNotes.trim().length < 20) {
      setError("Опишите ваш опыт своими словами хотя бы в 2-3 предложениях.");
      return;
    }
    setBuilding(true);
    setError("");
    try {
      const res = await api.buildResumeFromScratch({
        target_role: targetRole.trim(),
        experience_notes: experienceNotes.trim(),
        skills_text: skillsText.trim(),
        languages_text: languagesText.trim(),
        education_text: educationText.trim(),
        gender_mode: genderMode,
        target_language: targetLanguage,
        profile_id: profileId,
      });
      setResumeText(res.resume_text || "");
      setSuggestedSkills(res.suggested_skills || []);
      setStep(2);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось собрать резюме с ИИ");
    } finally {
      setBuilding(false);
    }
  };

  const handleAppendSuggestedSkill = (skill: string) => {
    const clean = sanitizeUiText(skill);
    if (!clean) return;
    if (resumeText.toLowerCase().includes(clean.toLowerCase())) {
      onNotify(`Навык «${clean}» уже есть в тексте резюме`, "info");
      return;
    }
    setResumeText((prev) => `${prev.trim()}\n- ${clean}`);
    onNotify(`Навык «${clean}» добавлен в текст резюме`, "success");
  };

  const handleApplyToProfile = async () => {
    const text = resumeText.trim();
    if (!text || applying) return;
    setApplying(true);
    try {
      await api.applyResumeToProfile({ resume_text: text, profile_id: profileId });
      await onProfileApplied();
      onNotify("Новое резюме сохранено в ваш профиль Отклика", "success");
      onClose();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Не удалось обновить профиль", "error");
    } finally {
      setApplying(false);
    }
  };

  const handleDownloadDocx = async () => {
    const text = resumeText.trim();
    if (!text || exportingDocx) return;
    setExportingDocx(true);
    try {
      const res = await api.exportResumeDocx({
        resume_text: text,
        target_role: targetRole.trim() || undefined,
      });
      const ok = await saveBase64File(res.filename || "resume.docx", res.content_b64);
      onNotify(
        ok ? `Файл ${res.filename || "resume.docx"} сохранён` : "Не удалось сохранить файл Word",
        ok ? "success" : "error",
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка экспорта в Word (.docx)", "error");
    } finally {
      setExportingDocx(false);
    }
  };

  const handleCopy = async () => {
    const text = resumeText.trim();
    if (!text) return;
    const ok = await copyToClipboard(text);
    if (ok) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    }
    onNotify(ok ? "Текст резюме скопирован" : "Не удалось скопировать", ok ? "success" : "error");
  };

  return (
    <div
      data-testid="modal-resume-from-scratch"
      className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
      style={{ backgroundColor: "var(--backdrop)" }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !building && !applying) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Создать резюме с нуля"
        className="w-full max-w-[760px] max-h-[86vh] rounded-2xl border flex flex-col overflow-hidden"
        style={{
          backgroundColor: "var(--bg-elevated)",
          borderColor: "var(--border-strong)",
          boxShadow: "var(--shadow-popover)",
        }}
      >
        {/* Шапка */}
        <div
          className="px-6 py-4 border-b flex items-start justify-between gap-3 shrink-0"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div className="min-w-0">
            <h3 className="text-[17px] font-semibold flex items-center gap-2" style={{ color: "var(--text-primary)" }}>
              <FilePlus2 size={17} strokeWidth={1.9} style={{ color: "var(--accent-primary)" }} />
              <span>Создать резюме с нуля</span>
            </h3>
            <p className="text-[13px] mt-0.5" style={{ color: "var(--text-secondary)" }}>
              {step === 1
                ? "Заполните 5 простых полей своими словами: ИИ оформит сильное структурированное резюме"
                : "Проверьте готовое резюме, при необходимости поправьте текст и сохраните"}
            </p>
          </div>
          <button
            type="button"
            disabled={building || applying}
            onClick={onClose}
            className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)] shrink-0"
            style={{ color: "var(--text-muted)" }}
            aria-label="Закрыть"
          >
            <X size={17} />
          </button>
        </div>

        {/* Тело */}
        {step === 1 ? (
          <form onSubmit={handleBuild} className="flex-1 min-h-0 flex flex-col overflow-hidden">
            <div className="p-6 space-y-3.5 overflow-y-auto visible-scroll flex-1 min-h-0">
              <div className="space-y-1">
                <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                  1. Желаемая должность
                </label>
                <input
                  autoFocus
                  data-testid="scratch-target-role"
                  value={targetRole}
                  onChange={(e) => {
                    setTargetRole(e.target.value);
                    if (error) setError("");
                  }}
                  placeholder="Например: Менеджер ВЭД, Финансовый аналитик, Координатор проектов"
                  className="w-full h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
                  style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                />
              </div>

              <div className="space-y-1">
                <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                  2. Опыт своими словами (где работали, какие задачи решали, чем гордитесь)
                </label>
                <textarea
                  rows={5}
                  data-testid="scratch-experience"
                  value={experienceNotes}
                  onChange={(e) => {
                    setExperienceNotes(e.target.value);
                    if (error) setError("");
                  }}
                  placeholder="Например: 3 года вела закупки и логистику из Китая, договаривалась с поставщиками, контролировала документы, сократила сроки поставок на 15%..."
                  className="w-full rounded-xl border p-3.5 text-[13.5px] leading-[1.58] outline-none resize-none visible-scroll"
                  style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                />
              </div>

              <div className="space-y-1">
                <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                  3. Ключевые навыки и программы
                </label>
                <input
                  data-testid="scratch-skills"
                  value={skillsText}
                  onChange={(e) => setSkillsText(e.target.value)}
                  placeholder="Например: Excel (ВПР, сводные), 1С, ВЭД, переговоры, CRM, документооборот"
                  className="w-full h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
                  style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                />
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="space-y-1">
                  <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                    4. Языки
                  </label>
                  <input
                    data-testid="scratch-languages"
                    value={languagesText}
                    onChange={(e) => setLanguagesText(e.target.value)}
                    placeholder="Русский - родной, Английский - B1"
                    className="w-full h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
                    style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                  />
                </div>

                <div className="space-y-1">
                  <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                    5. Образование и курсы
                  </label>
                  <input
                    data-testid="scratch-education"
                    value={educationText}
                    onChange={(e) => setEducationText(e.target.value)}
                    placeholder="Высшее экономическое, 2019; курсы Excel / ВЭД"
                    className="w-full h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
                    style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                  />
                </div>
              </div>

              {error && (
                <div
                  className="rounded-xl border px-3.5 py-2.5 text-[13px] flex items-start gap-2"
                  style={{
                    backgroundColor: "var(--status-danger-bg)",
                    borderColor: "var(--status-danger-border)",
                    color: "var(--status-danger)",
                  }}
                >
                  <AlertCircle size={15.5} strokeWidth={2} className="shrink-0 mt-0.5" />
                  <span>{error}</span>
                </div>
              )}
            </div>

            <div
              className="px-6 py-3.5 border-t flex items-center justify-end gap-2.5 shrink-0"
              style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
            >
              <button
                type="button"
                disabled={building}
                onClick={onClose}
                className="btn-outline h-9.5 px-4 rounded-xl text-[13.5px] font-medium"
              >
                Отмена
              </button>
              <button
                type="submit"
                data-testid="btn-build-scratch-resume"
                disabled={building || !targetRole.trim() || experienceNotes.trim().length < 15}
                className="btn-primary h-9.5 px-5 rounded-xl text-[13.5px] font-semibold inline-flex items-center gap-1.5"
              >
                {building ? (
                  <Loader2 size={14.5} strokeWidth={2} className="animate-spin" />
                ) : (
                  <Sparkles size={14.5} strokeWidth={2} />
                )}
                <span>{building ? "Собираем резюме..." : "Собрать резюме с ИИ"}</span>
              </button>
            </div>
          </form>
        ) : (
          <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
            <div className="p-6 space-y-3.5 flex-1 min-h-0 flex flex-col overflow-hidden">
              {suggestedSkills.length > 0 && (
                <div className="space-y-1.5 shrink-0">
                  <div className="text-[12px] font-medium" style={{ color: "var(--text-secondary)" }}>
                    Подсказки по навыкам (нажмите, чтобы добавить в текст):
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {suggestedSkills.map((sk) => (
                      <button
                        key={sk}
                        type="button"
                        onClick={() => handleAppendSuggestedSkill(sk)}
                        className="h-7 px-2.5 rounded-lg border text-[12px] font-medium inline-flex items-center gap-1 transition-colors hover:bg-[var(--bg-hover)]"
                        style={{
                          backgroundColor: "var(--bg-subtle)",
                          borderColor: "var(--border-hairline)",
                          color: "var(--text-primary)",
                        }}
                      >
                        <Plus size={11.5} strokeWidth={2.2} />
                        <span>{sanitizeUiText(sk)}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}

              <textarea
                data-testid="scratch-preview-textarea"
                value={resumeText}
                onChange={(e) => setResumeText(e.target.value)}
                className="flex-1 min-h-[260px] w-full rounded-xl border p-4 text-[13.5px] leading-[1.6] outline-none resize-none visible-scroll"
                style={{
                  backgroundColor: "var(--bg-letter)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--text-primary)",
                }}
              />
            </div>

            <div
              className="px-6 py-3.5 border-t flex flex-wrap items-center justify-between gap-2.5 shrink-0"
              style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
            >
              <button
                type="button"
                onClick={() => setStep(1)}
                className="btn-outline h-9.5 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
              >
                <ArrowLeft size={14} strokeWidth={2} />
                <span>Назад к анкете</span>
              </button>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => void handleCopy()}
                  className="btn-outline h-9.5 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                >
                  {copied ? <Check size={14} strokeWidth={2.4} /> : <Copy size={14} strokeWidth={1.9} />}
                  <span>{copied ? "Скопировано" : "Скопировать"}</span>
                </button>

                <button
                  type="button"
                  onClick={() => void handleDownloadDocx()}
                  disabled={exportingDocx || !resumeText.trim()}
                  className="btn-outline h-9.5 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                >
                  {exportingDocx ? (
                    <Loader2 size={14} strokeWidth={2} className="animate-spin" />
                  ) : (
                    <Download size={14} strokeWidth={1.9} />
                  )}
                  <span>Скачать Word (.docx)</span>
                </button>

                <button
                  type="button"
                  data-testid="btn-apply-scratch-profile"
                  onClick={() => void handleApplyToProfile()}
                  disabled={applying || !resumeText.trim()}
                  className="btn-primary h-9.5 px-4.5 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5"
                >
                  {applying ? (
                    <Loader2 size={14} strokeWidth={2} className="animate-spin" />
                  ) : (
                    <UserCheck size={14} strokeWidth={2} />
                  )}
                  <span>Сохранить в мой профиль</span>
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
