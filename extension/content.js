(() => {
  "use strict";

  const MAX_TEXT_LEN = 12000;

  function sanitizeText(value) {
    let s = String(value || "");
    if (!s) return "";
    s = s.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
    s = s.replace(/(\d)\s*[\u2014\u2013]\s*(\d)/g, "$1-$2");
    s = s.replace(/\s*[\u2014\u2013]\s*/g, " - ");
    s = s.replace(/\u00a0/g, " ");
    s = s.replace(/[ \t]+/g, " ");
    s = s.replace(/\n[ \t]+/g, "\n");
    s = s.replace(/[ \t]+\n/g, "\n");
    s = s.replace(/\n{3,}/g, "\n\n");
    return s.trim();
  }

  function sanitizeLine(value) {
    return sanitizeText(value).replace(/\n+/g, " ").replace(/\s{2,}/g, " ").trim();
  }

  function truncateText(value, limit = MAX_TEXT_LEN) {
    const clean = sanitizeText(value);
    if (clean.length <= limit) return clean;
    return clean.slice(0, limit).trim();
  }

  function readText(el) {
    if (!el) return "";
    const raw = typeof el.innerText === "string" ? el.innerText : el.textContent;
    return sanitizeText(raw || "");
  }

  function firstText(selectors, root = document) {
    for (const sel of selectors) {
      try {
        const el = root.querySelector(sel);
        const txt = sanitizeLine(el ? (el.innerText || el.textContent || "") : "");
        if (txt) return txt;
      } catch (_err) {
        // Игнорируем неподдерживаемый селектор
      }
    }
    return "";
  }

  function firstBlock(selectors, root = document) {
    let best = "";
    for (const sel of selectors) {
      try {
        const nodes = root.querySelectorAll(sel);
        for (const el of nodes) {
          const txt = readText(el);
          if (txt.length > best.length) best = txt;
        }
      } catch (_err) {
        // Игнорируем неподдерживаемый селектор
      }
    }
    return best;
  }

  function metaContent(selectors) {
    for (const sel of selectors) {
      try {
        const el = document.querySelector(sel);
        const val = el && el.getAttribute("content");
        if (val && sanitizeLine(val)) return sanitizeLine(val);
      } catch (_err) {
        // Продолжаем поиск мета-тегов
      }
    }
    return "";
  }

  function extractJsonLdJobPosting() {
    const result = { title: "", company: "", salary: "", description: "" };
    const scripts = document.querySelectorAll('script[type="application/ld+json"]');
    for (const script of scripts) {
      const raw = (script.textContent || "").trim();
      if (!raw) continue;
      let parsed;
      try {
        parsed = JSON.parse(raw);
      } catch (_err) {
        continue;
      }
      const stack = Array.isArray(parsed) ? parsed.slice() : [parsed];
      while (stack.length > 0) {
        const item = stack.shift();
        if (!item || typeof item !== "object") continue;
        if (Array.isArray(item["@graph"])) {
          for (const g of item["@graph"]) stack.push(g);
        }
        const typeVal = item["@type"];
        const isJob =
          typeVal === "JobPosting" ||
          (Array.isArray(typeVal) && typeVal.includes("JobPosting"));
        if (!isJob) continue;

        if (!result.title && item.title) {
          result.title = sanitizeLine(item.title);
        }
        if (!result.company && item.hiringOrganization) {
          if (typeof item.hiringOrganization === "string") {
            result.company = sanitizeLine(item.hiringOrganization);
          } else if (item.hiringOrganization.name) {
            result.company = sanitizeLine(item.hiringOrganization.name);
          }
        }
        if (!result.salary && item.baseSalary) {
          const sal = item.baseSalary;
          if (typeof sal === "string" || typeof sal === "number") {
            result.salary = sanitizeLine(sal);
          } else if (typeof sal === "object") {
            const currency = sanitizeLine(sal.currency || "");
            const val = sal.value;
            if (typeof val === "string" || typeof val === "number") {
              result.salary = sanitizeLine(`${val} ${currency}`);
            } else if (val && typeof val === "object") {
              const mn = val.minValue != null ? String(val.minValue) : "";
              const mx = val.maxValue != null ? String(val.maxValue) : "";
              const unit = val.unitText ? ` / ${sanitizeLine(val.unitText)}` : "";
              if (mn && mx) {
                result.salary = sanitizeLine(`${mn}-${mx} ${currency}${unit}`);
              } else if (mn || mx) {
                result.salary = sanitizeLine(`${mn || mx} ${currency}${unit}`);
              }
            }
          }
        }
        if (!result.description && item.description) {
          const tmp = document.createElement("div");
          tmp.innerHTML = String(item.description).replace(/<script[\s\S]*?<\/script>/gi, "");
          result.description = readText(tmp);
        }
      }
    }
    return result;
  }

  function extractSalaryFromText(text) {
    if (!text) return "";
    const patterns = [
      /(?:от\s+\d[\d\s]{2,12}(?:\s*до\s+\d[\d\s]{2,12})?|\d[\d\s]{2,12}\s*-\s*\d[\d\s]{2,12})\s*(?:руб\.?|₽|RUB|USD|\$|EUR|€|KZT|₸|тенге|тг\.?)/i,
      /(?:\$|€|₽|₸)\s*\d[\d\s,.kK]{1,12}(?:\s*-\s*(?:\$|€|₽|₸)?\s*\d[\d\s,.kK]{1,12})?(?:\s*\/\s*(?:yr|year|mo|month|hr|hour|мес|год))?/,
      /\d{2,3}\s*[kK]\s*-\s*\d{2,3}\s*[kK]\s*(?:USD|EUR|RUB|\$|€|₽)?/i
    ];
    for (const re of patterns) {
      const m = text.match(re);
      if (m && m[0]) return sanitizeLine(m[0]).slice(0, 80);
    }
    return "";
  }

  function extractMainContentFallback() {
    const candidates = [
      document.querySelector("main"),
      document.querySelector("article"),
      document.querySelector('[role="main"]'),
      document.body
    ];
    let target = null;
    for (const c of candidates) {
      if (c && (c.innerText || c.textContent || "").trim().length > 120) {
        target = c;
        break;
      }
    }
    if (!target) return "";

    const clone = target.cloneNode(true);
    const removeSelectors = [
      "script",
      "style",
      "noscript",
      "svg",
      "nav",
      "header",
      "footer",
      "aside",
      "form",
      "button",
      "[aria-hidden='true']"
    ];
    for (const sel of removeSelectors) {
      try {
        clone.querySelectorAll(sel).forEach((node) => node.remove());
      } catch (_err) {
        // Игнорируем ошибку очистки узлов
      }
    }
    return sanitizeText(clone.innerText || clone.textContent || "");
  }

  function extractLinkedIn() {
    return {
      site: "linkedin",
      title: firstText([
        ".job-details-jobs-unified-top-card__job-title h1",
        ".job-details-jobs-unified-top-card__job-title",
        ".jobs-unified-top-card__job-title",
        ".top-card-layout__title",
        "h1.t-24",
        "h1"
      ]),
      company: firstText([
        ".job-details-jobs-unified-top-card__company-name a",
        ".job-details-jobs-unified-top-card__company-name",
        ".jobs-unified-top-card__company-name a",
        ".jobs-unified-top-card__company-name",
        ".topcard__org-name-link",
        ".topcard__flavor"
      ]),
      salary: firstText([
        ".job-details-preferences-and-skills__pill",
        ".salary.compensation__salary",
        ".jobs-unified-top-card__job-insight--highlight"
      ]),
      description: firstBlock([
        "#job-details",
        ".jobs-description__content",
        ".jobs-description-content__text",
        ".jobs-box__html-content",
        ".description__text",
        ".show-more-less-html__markup"
      ])
    };
  }

  function extractHh() {
    return {
      site: "hh",
      title: firstText([
        '[data-qa="vacancy-title"]',
        "h1.bloko-header-section-1",
        "h1"
      ]),
      company: firstText([
        '[data-qa="vacancy-company-name"]',
        '[data-qa="bloko-header-2"]',
        ".vacancy-company-name"
      ]),
      salary: firstText([
        '[data-qa="vacancy-salary-compensation-type-net"]',
        '[data-qa="vacancy-salary-compensation-type-gross"]',
        '[data-qa="vacancy-salary"]',
        ".vacancy-title .magritte-text___pbpft_3-0-16"
      ]),
      description: firstBlock([
        '[data-qa="vacancy-description"]',
        ".vacancy-description",
        ".g-user-content"
      ])
    };
  }

  function extractHabrCareer() {
    return {
      site: "habr",
      title: firstText([
        ".page-title__title",
        ".vacancy-header__title",
        "h1"
      ]),
      company: firstText([
        ".company_name a",
        ".company_name",
        ".vacancy-company__title a",
        ".vacancy-company__title"
      ]),
      salary: firstText([
        ".basic-salary",
        ".vacancy-header__salary",
        ".salary"
      ]),
      description: firstBlock([
        ".vacancy-description__text",
        ".style-ugc",
        ".job_show_description"
      ])
    };
  }

  function extractRabotaRu() {
    return {
      site: "rabota",
      title: firstText([
        '[itemprop="title"]',
        ".vacancy-card__title",
        "h1.vacancy-title",
        "h1"
      ]),
      company: firstText([
        '[itemprop="hiringOrganization"] [itemprop="name"]',
        ".vacancy-company-stats__name",
        ".vacancy-card__company-name",
        ".vacancy-company__name"
      ]),
      salary: firstText([
        '[itemprop="baseSalary"]',
        ".vacancy-card__salary",
        ".vacancy-salary"
      ]),
      description: firstBlock([
        '[itemprop="description"]',
        ".vacancy-card__description",
        ".vacancy-description"
      ])
    };
  }

  function extractZarplataRu() {
    return {
      site: "zarplata",
      title: firstText([
        '[data-qa="vacancy-title"]',
        ".vacancy-title",
        "h1"
      ]),
      company: firstText([
        '[data-qa="vacancy-company-name"]',
        ".vacancy-company-name",
        ".company-name"
      ]),
      salary: firstText([
        '[data-qa="vacancy-salary"]',
        '[data-qa="vacancy-salary-compensation-type-net"]',
        ".vacancy-salary"
      ]),
      description: firstBlock([
        '[data-qa="vacancy-description"]',
        ".vacancy-description",
        ".g-user-content"
      ])
    };
  }

  function extractRemotive() {
    return {
      site: "remotive",
      title: firstText([
        "h1.tw-text-3xl",
        ".job-title",
        "h1"
      ]),
      company: firstText([
        ".company-name",
        'a[href*="/remote-companies/"]',
        "h2 a"
      ]),
      salary: firstText([
        ".job-salary",
        '[data-testid="salary"]',
        ".salary"
      ]),
      description: firstBlock([
        ".job-description",
        ".left-content",
        "main article"
      ])
    };
  }

  function extractRemoteOk() {
    return {
      site: "remoteok",
      title: firstText([
        ".company_and_position h2",
        'h1[itemprop="title"]',
        ".job-title",
        "h1"
      ]),
      company: firstText([
        ".company_and_position h3",
        '[itemprop="hiringOrganization"] [itemprop="name"]',
        ".company h3"
      ]),
      salary: firstText([
        ".salary",
        ".location.salary",
        ".compensation"
      ]),
      description: firstBlock([
        ".description .markdown",
        ".description",
        ".expandContents",
        '[itemprop="description"]'
      ])
    };
  }

  function pickSiteExtractor(hostname) {
    const h = String(hostname || "").toLowerCase();
    if (h.includes("linkedin.com")) return extractLinkedIn;
    if (h.includes("hh.ru") || h.includes("hh.kz")) return extractHh;
    if (h.includes("career.habr.com") || h.includes("habr.com")) return extractHabrCareer;
    if (h.includes("rabota.ru")) return extractRabotaRu;
    if (h.includes("zarplata.ru")) return extractZarplataRu;
    if (h.includes("remotive.com")) return extractRemotive;
    if (h.includes("remoteok.com") || h.includes("remoteok.io")) return extractRemoteOk;
    return () => ({ site: "generic", title: "", company: "", salary: "", description: "" });
  }

  function extractVacancyFromDom() {
    const url = String(window.location.href || "").trim();
    const host = String(window.location.hostname || "").toLowerCase();
    const siteData = pickSiteExtractor(host)();
    const jsonLd = extractJsonLdJobPosting();

    let title = sanitizeLine(
      siteData.title ||
      jsonLd.title ||
      firstText(["h1", '[itemprop="title"]']) ||
      metaContent(['meta[property="og:title"]', 'meta[name="twitter:title"]']) ||
      document.title ||
      ""
    );

    if (title.includes(" | ") && title.length > 75) {
      title = title.split(" | ")[0].trim();
    }

    const company = sanitizeLine(
      siteData.company ||
      jsonLd.company ||
      firstText(['[itemprop="hiringOrganization"] [itemprop="name"]', '[data-qa*="company"]']) ||
      metaContent(['meta[property="og:site_name"]']) ||
      ""
    );

    let description = sanitizeText(siteData.description || jsonLd.description || "");
    if (description.length < 180) {
      const fallbackBody = extractMainContentFallback();
      if (fallbackBody.length > description.length) {
        description = fallbackBody;
      }
    }

    let salary = sanitizeLine(siteData.salary || jsonLd.salary || "");
    if (salary && !/\d/.test(salary)) {
      salary = "";
    }
    if (!salary) {
      salary = extractSalaryFromText(description.slice(0, 1500));
    }

    return {
      title: title.slice(0, 180),
      company: company.slice(0, 120),
      salary: salary.slice(0, 80),
      raw_text: truncateText(description, MAX_TEXT_LEN),
      url: url,
      site: siteData.site || "generic"
    };
  }

  window.__otklikClipperExtract = extractVacancyFromDom;
  return extractVacancyFromDom();
})();
