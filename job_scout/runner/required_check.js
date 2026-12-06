// Final check before submit, independent of extract.js: every question the
// page marks required must hold a value. A question counts as required when
// its label/legend ends in "*", has a "required" class, or draws a "*" with
// CSS (::after / ::before), or when a control has required / aria-required.
// Returns [{label, why}] for each required question that holds no value.
() => {
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return s.visibility !== "hidden" && s.display !== "none" && (r.width > 0 || r.height > 0);
  };
  const clean = (t) => (t || "").replace(/\s+/g, " ").trim();
  const star = (el, which) => /\*/.test(getComputedStyle(el, which).content || "");
  const CHROME = "header, nav, footer, [role='banner'], [role='navigation'], [aria-hidden='true'], " +
    "[data-automation-id='header'], [data-automation-id='footerContainer'], [data-automation-id='utilityButtonBar']";
  const CONTROL = "input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]), " +
    "select, textarea, [role=combobox], [role=radiogroup], button[aria-pressed], button[aria-haspopup='listbox']";
  const HONEYPOT = /beecatcher|honeypot|^hp_|website_url_confirm/i;

  // the label's own first line ("Current location ✱", not the dropdown text inside it)
  const firstLine = (el) => clean(((el.innerText || el.textContent || "").split("\n").find((l) => clean(l)) || ""));
  const STAR = /[*✱]\s*$/;
  const strip = (t) => clean(t).replace(/\s*[*✱]\s*$/, "");
  const marked = (lab) => {
    const t = firstLine(lab);
    if (!t || /indicates (a )?required|required fields? (are )?marked|^[*✱]$/i.test(t)) return false;
    return STAR.test(t) || /(^|[\s_-])required\b/i.test(lab.className || "") ||
      star(lab, "::after") || star(lab, "::before");
  };
  // radios / checkboxes sharing a name are ONE question: the area holding all
  // of them plus the question text (a line that isn't an option label)
  const groupArea = (el) => {
    const t = (el.type || "").toLowerCase();
    if (!["radio", "checkbox"].includes(t) || !el.name) return null;
    const all = [...document.querySelectorAll(`input[name="${CSS.escape(el.name)}"]`)];
    if (all.length < 2) return null;
    let a = all[0].parentElement;
    while (a && !all.every((x) => a.contains(x))) a = a.parentElement;
    const opts = new Set(all.map((x) => clean((x.labels && x.labels[0] && x.labels[0].textContent) || x.value).toLowerCase()));
    for (let i = 0; a && a !== document.body && i < 4; i++, a = a.parentElement) {
      const q = (a.innerText || "").split("\n").map(clean)
        .filter((l) => l && !opts.has(l.toLowerCase()) && !/^[*✱]$/.test(l));
      if (q.length) return { box: a, label: strip(q[0]) };
    }
    return null;
  };
  // the question text above a control that has no <label> (Lever custom questions)
  const textArea = (el) => {
    for (let n = el.parentElement, i = 0; n && n !== document.body && i < 4; n = n.parentElement, i++) {
      // skip the control's own text (its value, a select's option list)
      const lab = n.querySelector("label, legend");   // a real label in this box wins
      if (lab && clean(lab.textContent)) return { box: n, label: strip(firstLine(lab)) };
      const own = new Set([clean(el.value || ""), ...(el.innerText || "").split("\n").map(clean)]);
      const lines = (n.innerText || "").split("\n").map(clean).filter((l) => l && !own.has(l) && !/^[*✱]$/.test(l)
        && !/^(select|choose|please select|start typing)\b/i.test(l));   // a dropdown's placeholder is not its name
      if (lines.length) return { box: n, label: strip(lines[0]) };
    }
    return null;
  };
  // the smallest ancestor that holds at least one control (the question's area)
  const areaOf = (start) => {
    if (start.htmlFor) {
      const c = document.getElementById(start.htmlFor);
      if (c) {
        const box = c.closest("[data-field-path], fieldset, [data-automation-id^='formField']");
        if (box) return box;
      }
    }
    let node = start;
    for (let i = 0; i < 6 && node && node !== document.body; i++, node = node.parentElement) {
      if (node.matches(CONTROL) || node.querySelector(CONTROL)) return node;
    }
    return null;
  };
  // a required control's question area: its field wrapper, else the nearest
  // ancestor holding its label (or any label/legend)
  const fieldBox = (el) => {
    const fixed = el.closest("[data-field-path], fieldset, [data-automation-id^='formField']");
    if (fixed) return fixed;
    const lab = el.labels && el.labels[0];
    // deep enough for react-select (Greenhouse): the input sits ~6 levels below its label's box
    for (let n = el.parentElement, i = 0; n && n !== document.body && i < 8; n = n.parentElement, i++) {
      if (lab ? n.contains(lab) : n.querySelector("label, legend")) return n;
    }
    return el.parentElement;
  };
  const hasValue = (box) => {
    const own = box.matches("input, select, textarea") ? [box] : [];
    for (const el of [...own, ...box.querySelectorAll("input, select, textarea")]) {
      const t = (el.type || "").toLowerCase();
      if (["hidden", "submit", "button", "reset", "image"].includes(t)) continue;
      if (t === "radio" || t === "checkbox") { if (el.checked) return true; continue; }
      if (t === "file") { if (el.files && el.files.length) return true; continue; }
      if (el.tagName === "SELECT") {
        const o = el.options[el.selectedIndex];
        if (o && el.value !== "" && !/^\s*(select|choose|please select|--)/i.test(o.text)) return true;
        continue;
      }
      if (clean(el.value)) return true;
    }
    if (box.querySelector("button[aria-pressed='true'], [role=radio][aria-checked='true'], " +
        "[role=checkbox][aria-checked='true'], [class*='single-value' i], [class*='singleValue' i], " +
        "[class*='multi-value' i], [class*='multiValue' i], [data-automation-id='selectedItem']")) return true;
    for (const b of box.querySelectorAll("button[aria-haspopup='listbox']")) {
      if (clean(b.innerText) && !/^select one$/i.test(clean(b.innerText))) return true;
    }
    // an uploaded file shown by name next to its (now empty) file input
    if (box.querySelector("input[type=file]") && /\.(pdf|docx?|txt|rtf)\b/i.test(box.innerText || "")) return true;
    return false;
  };

  const areas = new Map();  // area element -> label text
  const add = (box, label) => {
    if (!box || box.closest(CHROME) || !visible(box)) return;
    for (const [other] of areas) if (other.contains(box) || box.contains(other)) {
      if (box.contains(other)) return;      // keep the smaller area
      areas.delete(other);
    }
    areas.set(box, label);
  };
  document.querySelectorAll("label, legend, [class*='question-title' i]").forEach((lab) => {
    if (!visible(lab) || lab.closest(CHROME) || !marked(lab)) return;
    // an option's own label ("Yes*" inside a radio) is not the question
    const own = lab.htmlFor && document.getElementById(lab.htmlFor);
    if (own && ["radio", "checkbox"].includes((own.type || "").toLowerCase()) && own.closest("fieldset, [role=radiogroup]")) return;
    add(areaOf(lab), strip(firstLine(lab)));
  });
  document.querySelectorAll("[required], [aria-required='true']").forEach((el) => {
    if (HONEYPOT.test(el.name || "") || HONEYPOT.test(el.getAttribute("data-automation-id") || "")) return;
    if ((el.type || "").toLowerCase() === "hidden") return;
    const g = groupArea(el);
    if (g) return add(g.box, g.label);
    const own = el.labels && el.labels[0];
    const fixed = el.closest("[data-field-path], fieldset, [data-automation-id^='formField']");
    if (fixed || own) {
      const lab = own || fixed.querySelector("label, legend");
      const ta = lab ? null : textArea(el);
      return add(fixed || fieldBox(el), lab ? strip(firstLine(lab)) : ta ? ta.label : strip(el.name || el.id));
    }
    // no label of its own: the question text just above it (not some other field's label)
    const ta = textArea(el);
    add(ta ? ta.box : el.parentElement, ta ? ta.label : strip(el.getAttribute("aria-label") || el.name || el.id));
  });
  const out = [];
  const inOrder = [...areas.keys()].sort((a, b) =>
    a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
  for (const box of inOrder) if (!hasValue(box)) out.push({ label: areas.get(box).slice(0, 150), why: "no value" });
  return out;
}
