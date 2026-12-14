/* Ronny Kraitman · AI chat client */
(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* ───────────── Circuit pulses on top of the background art ───────────── */
  function startCircuit() {
    const canvas = $("#circuit");
    const ctx = canvas.getContext("2d");
    const GRID = 44;
    let w = 0, h = 0, dpr = 1, pulses = [];

    const resize = () => {
      dpr = Math.min(devicePixelRatio || 1, 2);
      w = canvas.clientWidth; h = canvas.clientHeight;
      canvas.width = w * dpr; canvas.height = h * dpr;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    const DIRS = [[1, 0], [-1, 0], [0, 1], [0, -1]];
    const spawn = () => {
      // bias pulses to the right side where the circuitry lives in the artwork
      const minX = w < 960 ? 0 : w * 0.42;
      const x = Math.round((minX + Math.random() * (w - minX)) / GRID) * GRID;
      const y = Math.round((Math.random() * h) / GRID) * GRID;
      const [dx, dy] = DIRS[(Math.random() * 4) | 0];
      return {
        pts: [[x, y]], x, y, dx, dy,
        speed: 1.2 + Math.random() * 1.8,
        life: 220 + Math.random() * 260,
        hue: Math.random() < 0.75 ? 192 : 250,
      };
    };
    const COUNT = () => (w < 960 ? 6 : 14);

    const tick = () => {
      ctx.clearRect(0, 0, w, h);
      while (pulses.length < COUNT()) pulses.push(spawn());
      pulses = pulses.filter((p) => p.life > 0 && p.x > -GRID && p.x < w + GRID && p.y > -GRID && p.y < h + GRID);

      for (const p of pulses) {
        p.x += p.dx * p.speed; p.y += p.dy * p.speed; p.life -= 1;
        const onNode = Math.abs(p.x % GRID) < p.speed && Math.abs(p.y % GRID) < p.speed;
        if (onNode && Math.random() < 0.22) {
          p.pts.push([p.x, p.y]);
          [p.dx, p.dy] = p.dx ? [0, Math.random() < 0.5 ? 1 : -1] : [Math.random() < 0.5 ? 1 : -1, 0];
        }
        const fade = Math.min(1, p.life / 60);
        const path = [...p.pts.slice(-4), [p.x, p.y]];
        ctx.lineWidth = 1.4;
        ctx.strokeStyle = `hsla(${p.hue}, 100%, 65%, ${0.35 * fade})`;
        ctx.shadowColor = `hsla(${p.hue}, 100%, 60%, ${fade})`;
        ctx.shadowBlur = 10;
        ctx.beginPath();
        path.forEach(([px, py], i) => (i ? ctx.lineTo(px, py) : ctx.moveTo(px, py)));
        ctx.stroke();
        ctx.fillStyle = `hsla(${p.hue}, 100%, 80%, ${fade})`;
        ctx.beginPath(); ctx.arc(p.x, p.y, 1.8, 0, Math.PI * 2); ctx.fill();
        if (p.pts.length > 6) p.pts.shift();
      }
      ctx.shadowBlur = 0;
      raf = requestAnimationFrame(tick);
    };

    let raf = 0;
    resize();
    addEventListener("resize", resize);
    document.addEventListener("visibilitychange", () => {
      cancelAnimationFrame(raf);
      if (!document.hidden) raf = requestAnimationFrame(tick);
    });
    raf = requestAnimationFrame(tick);
  }

  /* ───────────── Typed role line ───────────── */
  function startTyping() {
    const el = $("#typed");
    const lines = [
      "Senior AI & Backend Engineer",
      "LLM agents · RAG · production AI",
      "e-commerce agent from zero to hero",
      "distributed data · Kafka · Airflow",
      "ML from whiteboard to 20ms serving",
    ];
    let li = 0, ci = lines[0].length, deleting = true;
    const step = () => {
      const line = lines[li];
      if (deleting) {
        ci--;
        if (ci <= 0) { deleting = false; li = (li + 1) % lines.length; }
      } else {
        ci++;
        if (ci >= lines[li].length) { deleting = true; el.textContent = lines[li]; return setTimeout(step, 2600); }
      }
      el.textContent = (deleting ? line : lines[li]).slice(0, ci);
      setTimeout(step, deleting ? 28 : 55);
    };
    setTimeout(step, 3200);
  }

  /* ───────────── Mobile: size the layout to the visual viewport ─────────────
     iOS Safari doesn't shrink the layout when the on-screen keyboard opens, so the composer would end up
     under the keyboard. On narrow screens we pin the shell to the visual viewport height/offset instead.
     Desktop (> 960px) is never touched. */
  const mobileMQ = matchMedia("(max-width: 960px)");
  const finePointer = matchMedia("(pointer: fine)");
  function fitViewport() {
    const root = document.documentElement;
    const vv = window.visualViewport;
    if (!vv || !mobileMQ.matches) {
      root.style.removeProperty("--app-h");
      root.style.removeProperty("--app-y");
      root.classList.remove("kb-open");
      return;
    }
    if (vv.scale > 1.05) return; // user is pinch-zooming: leave the layout alone
    root.style.setProperty("--app-h", `${Math.round(vv.height)}px`);
    root.style.setProperty("--app-y", `${Math.round(vv.offsetTop)}px`);
    root.classList.toggle("kb-open", vv.height < root.clientHeight * 0.75);
    if (window.scrollY) window.scrollTo(0, 0); // iOS scrolls the page to reveal the input; undo it
  }
  if (window.visualViewport) {
    visualViewport.addEventListener("resize", fitViewport);
    visualViewport.addEventListener("scroll", fitViewport);
  }
  mobileMQ.addEventListener("change", fitViewport);
  fitViewport();

  /* ───────────── Chat ───────────── */
  const STORE_KEY = "rk.chat.v1";
  const USER_AVATAR_KEY = "rk.avatar";
  const BOT_AVATAR = "/media/ronnyk_avatar.jpg";
  const GREETINGS = [
    "Hey, I'm **Ronny** — well, my AI twin 🤖. I'm an AI Engineer who builds **agentic systems and LLM services** that actually survive production.\n\n" +
      "Ask me about multi-agent architectures, `LangGraph`, RAG, or how I keep LLM latency and token costs in check. What's your name?",
    "Hi there! I'm Ronny's digital twin — yes, an AI agent describing the guy who builds AI agents. Very meta. 🌀\n\n" +
      "Curious how I designed a **distributed Consumer Agent** with a graph-based router and async worker agents? Ask away — but first, who am I talking to?",
    "Welcome! 👋 I'm **Ronny** (the AI edition). By day I architect **LLM-powered agents** with `Python`, `FastAPI` and `LangGraph`; by night I… also do that, honestly.\n\n" +
      "Ask me about agent orchestration, tool registries, or `MCP` integrations. What should I call you?",
    "Hey! AI-Ronny here 🤖. The real one is probably coding with music on and dancing a little — so I'm covering for him.\n\n" +
      "I can tell you about **production-grade agentic AI**, semantic caching with `Redis`, or evaluating agents on `AWS Bedrock`. What's your name?",
    "Hello, human! I'm Ronny's AI twin, trained on his resume and a healthy dose of backend opinions. ⚙️\n\n" +
      "Want to hear how I took **LLM features** from a developer toy to a profitable product? Or how I scale agents without blocking? Tell me your name first!",
    "Hi! I'm **Ronny** — or at least the version of me that never needs coffee ☕. I build **AI agents and LLM pipelines** end to end: architecture, tooling, evals, and scale.\n\n" +
      "Ask me about RAG for product discovery, prompt engineering, or golden-path agent evals. Who do I have the pleasure of chatting with?",
    "Hey there! You've reached Ronny's **AI agent** — fittingly, built by a guy who builds AI agents for a living. 🧠\n\n" +
      "Ask me about routing queries to specialized workers, cutting token usage, or leading a team into the **GenAI world**. What's your name?",
    "Shalom from Tel Aviv! 🌊 I'm Ronny's AI twin. I love backend, quite despise frontend, and spend my days shipping **agentic AI** to production.\n\n" +
      "Ask me anything about `LangGraph`, distributed agent architectures, or my journey from big data to AI engineering. And you are…?",
  ];
  const pickGreeting = (exclude) => {
    const pool = GREETINGS.filter((g) => g !== exclude);
    return pool[(Math.random() * pool.length) | 0];
  };
  const THINKING_STEPS = ["parsing intent", "retrieving resume context", "reasoning over experience", "composing answer"];

  const els = {
    console: $(".console"),
    list: $("#messages"),
    form: $("#composer"),
    input: $("#input"),
    send: $("#sendBtn"),
    reset: $("#resetBtn"),
    suggestions: $("#suggestions"),
    session: $("#sessionId"),
    last: $("#lastLatency"),
    model: $("#modelLabel"),
    resumeTpl: $("#tpl-resume-card"),
    bookingTpl: $("#tpl-booking-card"),
  };

  const userAvatar =
    sessionStorage.getItem(USER_AVATAR_KEY) ||
    (() => {
      const a = `/media/avatar_${1 + ((Math.random() * 9) | 0)}.png`;
      sessionStorage.setItem(USER_AVATAR_KEY, a);
      return a;
    })();

  let state = load();
  let controller = null;
  let suggestController = null;

  // The hard-coded starters in index.html; after the first exchange the LLM proposes follow-ups.
  const DEFAULT_SUGGESTIONS = [...els.suggestions.querySelectorAll("button[data-q]")].map((b) => ({
    q: b.dataset.q,
    label: b.textContent,
  }));

  function newState(prevGreeting) {
    return {
      session: crypto.getRandomValues(new Uint32Array(1))[0].toString(16).padStart(8, "0"),
      messages: [{ role: "assistant", content: pickGreeting(prevGreeting), local: true }],
    };
  }
  function load() {
    try {
      const s = JSON.parse(sessionStorage.getItem(STORE_KEY));
      if (s && Array.isArray(s.messages)) return s;
    } catch { /* ignore */ }
    return newState();
  }
  const save = () => sessionStorage.setItem(STORE_KEY, JSON.stringify(state));

  /* Markdown (marked + DOMPurify + highlight.js) */
  let mdReady = false;
  function setupMarkdown() {
    if (mdReady || !window.marked || !window.DOMPurify) return mdReady;
    marked.setOptions({ gfm: true, breaks: true });
    DOMPurify.addHook("afterSanitizeAttributes", (node) => {
      if (node.tagName === "A" && !(node.getAttribute("href") || "").startsWith("mailto:")) {
        node.setAttribute("target", "_blank");
        node.setAttribute("rel", "noopener noreferrer");
      }
    });
    return (mdReady = true);
  }
  function renderInto(el, text, final) {
    if (setupMarkdown()) {
      el.innerHTML = DOMPurify.sanitize(marked.parse(text));
      if (final && window.hljs) el.querySelectorAll("pre code").forEach((c) => hljs.highlightElement(c));
    } else {
      el.textContent = text;
    }
  }

  const nearBottom = () => els.list.scrollHeight - els.list.scrollTop - els.list.clientHeight < 120;
  const scrollDown = (force) => { if (force || nearBottom()) els.list.scrollTop = els.list.scrollHeight; };

  // Keep the log pinned to the bottom when its viewport shrinks (e.g. the suggestion row appears
  // or wraps after a reply), otherwise the last lines end up hidden behind the follow-up chips.
  let pinned = true;
  els.list.addEventListener("scroll", () => { pinned = nearBottom(); }, { passive: true });
  new ResizeObserver(() => { if (pinned) els.list.scrollTop = els.list.scrollHeight; }).observe(els.list);

  function metaHTML(meta) {
    if (!meta) return "";
    const s = (meta.latency_ms / 1000).toFixed(2);
    const tok = Math.max(1, Math.round(meta.chars / 4));
    return `<span>⏱ <b>${s}s</b></span><span>ttft <b>${meta.ttft_ms}ms</b></span><span>~<b>${tok}</b> tokens</span>`;
  }

  function buildMessage(msg) {
    const isUser = msg.role === "user";
    const wrap = document.createElement("article");
    wrap.className = `msg ${isUser ? "msg--user" : "msg--bot"}${msg.error ? " msg--error" : ""}`;

    const img = document.createElement("img");
    img.className = "msg__avatar";
    img.alt = isUser ? "You" : "Ronny";
    img.src = isUser ? userAvatar : BOT_AVATAR;

    const col = document.createElement("div");
    col.className = "msg__col";
    const body = document.createElement("div");
    body.className = "msg__body";
    if (isUser) body.textContent = msg.content;
    else renderInto(body, msg.content, true);
    col.append(body);

    if (msg.tool === "resume") col.append(els.resumeTpl.content.cloneNode(true));
    if (msg.tool === "booking-open" || msg.tool === "booking-suggest") {
      col.append(createBookingCard(msg));
    }
    if (msg.meta) {
      const meta = document.createElement("div");
      meta.className = "msg__meta";
      meta.innerHTML = metaHTML(msg.meta);
      col.append(meta);
    }
    wrap.append(img, col);
    return { wrap, col, body };
  }

  function renderAll() {
    els.list.replaceChildren(...state.messages.map((m) => buildMessage(m).wrap));
    els.session.textContent = state.session;
    const started = state.messages.some((m) => m.role === "user");
    if (!started) renderSuggestions(DEFAULT_SUGGESTIONS);
    else if (state.suggestions?.length) renderSuggestions(toChips(state.suggestions));
    else hideSuggestions();
    scrollDown(true);
  }

  /* ───────────── Inline Interview Booking Card ───────────── */
  let bookingCardSeq = 0;
  const SUPPORTS_USER_INVALID = CSS.supports("selector(:user-invalid)");
  const userTimeZone = (() => {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Jerusalem"; }
    catch { return "Asia/Jerusalem"; }
  })();

  function formatSlotLabels(startIso, endIso, hostTz) {
    const formatPair = (tz) => {
      if (typeof Temporal !== "undefined" && Temporal.Instant) {
        const s = Temporal.Instant.from(startIso).toZonedDateTimeISO(tz);
        const e = Temporal.Instant.from(endIso).toZonedDateTimeISO(tz);
        const day = s.toLocaleString(undefined, { weekday: "short", month: "short", day: "numeric" });
        const t1 = s.toLocaleString(undefined, { hour: "numeric", minute: "2-digit" });
        const t2 = e.toLocaleString(undefined, { hour: "numeric", minute: "2-digit", timeZoneName: "short" });
        return `${day} · ${t1}–${t2}`;
      }
      const s = new Date(startIso);
      const e = new Date(endIso);
      const day = new Intl.DateTimeFormat(undefined, { weekday: "short", month: "short", day: "numeric", timeZone: tz }).format(s);
      const t1 = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit", timeZone: tz }).format(s);
      const t2 = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit", timeZoneName: "short", timeZone: tz }).format(e);
      return `${day} · ${t1}–${t2}`;
    };
    const primary = formatPair(userTimeZone);
    const secondary = userTimeZone !== hostTz ? `Israel time: ${formatPair(hostTz)}` : "30 min · Israel time";
    return { primary, secondary };
  }

  function syncFieldAria(input, forceShowError = false) {
    const errorId = input.dataset.error;
    if (input.validity.valid) {
      input.classList.remove("user-invalid-fallback");
    } else if (forceShowError || (!SUPPORTS_USER_INVALID && input.dataset.touched === "1")) {
      input.classList.add("user-invalid-fallback");
    }
    if (!SUPPORTS_USER_INVALID && (forceShowError || input.dataset.touched === "1")) {
      input.classList.toggle("user-valid-fallback", input.validity.valid);
    }
    const invalid = !input.validity.valid && (
      input.classList.contains("user-invalid-fallback") ||
      (SUPPORTS_USER_INVALID && input.matches(":user-invalid"))
    );
    input.setAttribute("aria-invalid", invalid ? "true" : "false");
    if (errorId) {
      const ids = (input.getAttribute("aria-describedby") || "").split(/\s+/).filter((id) => id && id !== errorId);
      if (invalid) ids.push(errorId);
      if (ids.length) input.setAttribute("aria-describedby", ids.join(" "));
      else input.removeAttribute("aria-describedby");
    }
  }

  function createBookingCard(msg) {
    const uid = ++bookingCardSeq;
    const frag = els.bookingTpl.content.cloneNode(true);
    const card = frag.querySelector(".booking-card");
    const toggleBtn = card.querySelector(".booking-card__toggle");
    const panel = card.querySelector(".booking-card__panel");
    const panelId = `booking-panel-${uid}`;
    panel.id = panelId;
    toggleBtn.setAttribute("aria-controls", panelId);

    const renderConfirmedNotice = (text) => {
      toggleBtn.hidden = true;
      panel.hidden = false;
      panel.replaceChildren();
      const box = document.createElement("div");
      box.className = "booking-card__status booking-card__status--success";
      box.setAttribute("role", "status");
      box.setAttribute("aria-live", "polite");
      const strong = document.createElement("strong");
      strong.textContent = "Almost booked — check your inbox!";
      const p = document.createElement("div");
      p.textContent = text;
      box.append(strong, p);
      panel.append(box);
      scrollDown();
    };

    if (msg.bookingDone) {
      renderConfirmedNotice(msg.bookingDone);
      return card;
    }

    const renderSlots = (data) => {
      panel.replaceChildren();
      const slots = Array.isArray(data.slots) ? data.slots : [];
      const hostTz = data.timezone || "Asia/Jerusalem";

      if (!slots.length) {
        const empty = document.createElement("div");
        empty.className = "booking-card__empty";
        empty.innerHTML =
          'No open 30-minute interview slots in the next 7 days. Feel free to reach out directly at ' +
          '<a href="mailto:ronnykraitman@gmail.com">ronnykraitman@gmail.com</a>.';
        panel.append(empty);
        scrollDown();
        return;
      }

      const form = document.createElement("form");
      form.className = "booking-card__form";
      form.method = "POST";
      form.action = "/api/interview/request";
      form.noValidate = true;

      const fieldset = document.createElement("fieldset");
      fieldset.className = "booking-fieldset";
      const legend = document.createElement("legend");
      legend.textContent = `Pick one of the next ${slots.length} available slots (30 min):`;
      fieldset.append(legend);

      const list = document.createElement("div");
      list.className = "booking-slots";

      slots.forEach((slot, idx) => {
        const row = document.createElement("div");
        row.className = "booking-slot";
        const radioId = `slot-${uid}-${idx}`;
        const input = document.createElement("input");
        input.type = "radio";
        input.name = "slot_token";
        input.id = radioId;
        input.value = slot.token;
        input.required = true;
        input.className = "visually-hidden";

        const label = document.createElement("label");
        label.className = "booking-slot__label";
        label.htmlFor = radioId;
        const { primary, secondary } = formatSlotLabels(slot.start, slot.end, hostTz);
        const span1 = document.createElement("span");
        span1.className = "booking-slot__primary";
        span1.textContent = primary;
        const span2 = document.createElement("span");
        span2.className = "booking-slot__secondary";
        span2.textContent = secondary;
        label.append(span1, span2);
        row.append(input, label);
        list.append(row);
      });
      fieldset.append(list);
      form.append(fieldset);

      const fields = document.createElement("div");
      fields.className = "booking-fields";
      fields.hidden = true;

      const makeField = ({ id, name, labelText, type = "text", required = true, autocomplete, placeholder, errorText, maxLength = 80, minLength, enterkeyhint = "next", identifier = false }) => {
        const wrap = document.createElement("div");
        wrap.className = "booking-field";
        const lbl = document.createElement("label");
        lbl.htmlFor = id;
        lbl.textContent = labelText + " ";
        const tag = document.createElement("span");
        tag.className = required ? "booking-field__req" : "booking-field__opt";
        tag.textContent = required ? "*" : "(optional)";
        if (required) tag.setAttribute("aria-hidden", "true");
        lbl.append(tag);

        const inp = document.createElement("input");
        inp.type = type;
        inp.id = id;
        inp.name = name;
        inp.required = required;
        inp.maxLength = maxLength;
        if (minLength) inp.minLength = minLength;
        if (autocomplete) inp.autocomplete = autocomplete;
        if (placeholder) inp.placeholder = placeholder;
        inp.setAttribute("enterkeyhint", enterkeyhint);
        inp.setAttribute("aria-invalid", "false");
        if (identifier) {
          inp.setAttribute("autocorrect", "off");
          inp.setAttribute("autocapitalize", "none");
          inp.spellcheck = false;
        }

        wrap.append(lbl, inp);
        if (errorText) {
          const errId = `${id}-err`;
          inp.dataset.error = errId;
          const err = document.createElement("div");
          err.id = errId;
          err.className = "booking-field__error";
          err.textContent = `Error: ${errorText}`;
          wrap.append(err);
        }
        return { wrap, inp };
      };

      const fName = makeField({
        id: `bk-name-${uid}`,
        name: "name",
        labelText: "Full name",
        autocomplete: "name",
        placeholder: "Agam Cohen",
        minLength: 2,
        maxLength: 80,
        errorText: "Please enter your name (at least 2 characters).",
      });
      const fEmail = makeField({
        id: `bk-email-${uid}`,
        name: "email",
        labelText: "Work email",
        type: "email",
        autocomplete: "email",
        placeholder: "agam@company.com",
        maxLength: 120,
        identifier: true,
        errorText: "Enter a valid email address in the format name@company.com.",
      });
      const fCompany = makeField({
        id: `bk-company-${uid}`,
        name: "company",
        labelText: "Company",
        autocomplete: "organization",
        placeholder: "Acme AI",
        minLength: 1,
        maxLength: 80,
        errorText: "Please enter your company or organization name.",
      });
      const fRole = makeField({
        id: `bk-role-${uid}`,
        name: "role",
        labelText: "Role or topic",
        required: false,
        placeholder: "Senior AI Engineer intro",
        maxLength: 160,
        enterkeyhint: "done",
      });

      // Hidden honeypot field for bots (hidden from keyboard & assistive tech)
      const honeypot = document.createElement("input");
      honeypot.type = "text";
      honeypot.name = "website";
      honeypot.className = "booking-honeypot";
      honeypot.tabIndex = -1;
      honeypot.setAttribute("aria-hidden", "true");
      honeypot.autocomplete = "off";

      const submitBtn = document.createElement("button");
      submitBtn.type = "submit";
      submitBtn.className = "booking-card__submit";
      submitBtn.textContent = "Send confirmation email";

      const note = document.createElement("p");
      note.className = "booking-card__note";
      note.textContent = "You'll get a one-click email link (valid 30 min) to verify and lock in the slot.";

      fields.append(fName.wrap, fEmail.wrap, fCompany.wrap, fRole.wrap, honeypot, submitBtn, note);
      form.append(fields);

      const status = document.createElement("div");
      status.className = "booking-card__status";
      status.setAttribute("role", "status");
      status.setAttribute("aria-live", "polite");
      form.append(status);

      const inputs = [fName.inp, fEmail.inp, fCompany.inp, fRole.inp];
      inputs.forEach((inp) => {
        inp.addEventListener("blur", () => {
          inp.dataset.touched = "1";
          syncFieldAria(inp);
        });
        inp.addEventListener("input", () => {
          if (inp.getAttribute("aria-invalid") === "true" || inp.dataset.touched === "1") {
            syncFieldAria(inp);
          }
        });
      });

      list.addEventListener("change", () => {
        const wasHidden = fields.hidden;
        fields.hidden = false;
        status.textContent = "";
        status.className = "booking-card__status";
        if (wasHidden) {
          scrollDown(true);
          fields.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "nearest" });
          if (finePointer.matches) fName.inp.focus({ preventScroll: true });
        }
      });

      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        status.textContent = "";
        status.className = "booking-card__status";

        const selected = form.querySelector('input[name="slot_token"]:checked');
        if (!selected) {
          status.className = "booking-card__status booking-card__status--error";
          status.textContent = "Error: Please select one of the available time slots first.";
          list.querySelector("input")?.focus();
          return;
        }

        let firstInvalid = null;
        for (const inp of inputs) {
          inp.dataset.touched = "1";
          if (!inp.validity.valid) {
            syncFieldAria(inp, true);
            if (!firstInvalid) firstInvalid = inp;
          } else {
            syncFieldAria(inp);
          }
        }
        if (firstInvalid) {
          firstInvalid.focus();
          return;
        }

        submitBtn.disabled = true;
        submitBtn.textContent = "Sending confirmation link…";
        try {
          const res = await fetch("/api/interview/request", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              slot_token: selected.value,
              name: fName.inp.value,
              email: fEmail.inp.value,
              company: fCompany.inp.value,
              role: fRole.inp.value,
              website: honeypot.value,
            }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            status.className = "booking-card__status booking-card__status--error";
            status.textContent = data.error || "Could not send confirmation email. Please try again.";
            if (res.status === 409) {
              // Slot was taken; offer quick reload
              const reload = document.createElement("button");
              reload.type = "button";
              reload.className = "booking-card__retry";
              reload.textContent = "Refresh slots";
              reload.style.marginTop = "8px";
              reload.addEventListener("click", loadSlots);
              status.append(document.createElement("br"), reload);
            }
            return;
          }
          msg.bookingDone = data.message || "Check your inbox and click the confirmation link within 30 minutes.";
          save();
          renderConfirmedNotice(msg.bookingDone);
        } catch {
          status.className = "booking-card__status booking-card__status--error";
          status.textContent = "Network error while sending confirmation email. Please try again.";
        } finally {
          submitBtn.disabled = false;
          submitBtn.textContent = "Send confirmation email";
        }
      });

      panel.append(form);
      scrollDown();
    };

    const loadSlots = async () => {
      toggleBtn.hidden = true;
      toggleBtn.setAttribute("aria-expanded", "true");
      panel.hidden = false;
      panel.innerHTML =
        '<div class="booking-loading" aria-busy="true" aria-label="Loading available slots">' +
        '<div class="booking-skeleton"></div><div class="booking-skeleton"></div><div class="booking-skeleton"></div>' +
        "</div>";
      scrollDown();
      try {
        const res = await fetch("/api/interview/slots");
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.error || "Could not load available slots right now.");
        renderSlots(data);
      } catch (err) {
        panel.replaceChildren();
        const errBox = document.createElement("div");
        errBox.className = "booking-card__status booking-card__status--error";
        errBox.setAttribute("role", "status");
        errBox.textContent = err.message || "Could not load available slots right now.";
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "booking-card__retry";
        retry.textContent = "Try again";
        retry.style.marginTop = "10px";
        retry.addEventListener("click", loadSlots);
        panel.append(errBox, retry);
        scrollDown();
      }
    };

    toggleBtn.addEventListener("click", loadSlots);
    if (msg.tool === "booking-open") loadSlots();
    return card;
  }

  /* ───────────── Suggestions: static starters, then LLM-generated follow-ups ───────────── */
  // Follow-ups are { label, question }: a short chip label + the full question that gets sent.
  // Plain strings are accepted too (older sessions saved in localStorage).
  const toChips = (items) =>
    items
      .map((s) => (typeof s === "string" ? { q: s, label: s } : { q: s?.question, label: s?.label || s?.question }))
      .filter((c) => typeof c.q === "string" && c.q && typeof c.label === "string");

  function renderSuggestions(items) {
    els.suggestions.classList.remove("is-loading");
    els.suggestions.setAttribute("aria-busy", "false");
    els.suggestions.replaceChildren(
      ...items.map(({ q, label }) => {
        const b = document.createElement("button");
        b.type = "button";
        b.dataset.q = q;
        b.textContent = label;
        if (label !== q) b.title = q;
        return b;
      })
    );
    els.suggestions.scrollLeft = 0;
    els.suggestions.hidden = !items.length;
  }
  function hideSuggestions() {
    els.suggestions.hidden = true;
    els.suggestions.classList.remove("is-loading");
    els.suggestions.replaceChildren();
  }
  function showSuggestionSkeleton() {
    els.suggestions.classList.add("is-loading");
    els.suggestions.setAttribute("aria-busy", "true");
    els.suggestions.replaceChildren(
      ...[0, 1, 2].map(() => Object.assign(document.createElement("span"), { className: "suggestion-skeleton" }))
    );
    els.suggestions.hidden = false;
  }
  const chatHistory = () =>
    state.messages.filter((m) => !m.local && !m.error).map(({ role, content }) => ({ role, content }));

  async function loadSuggestions() {
    suggestController?.abort();
    const ctrl = (suggestController = new AbortController());
    const session = state.session;
    showSuggestionSkeleton();
    try {
      const res = await fetch("/api/suggestions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ messages: chatHistory() }),
        signal: ctrl.signal,
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const { questions } = await res.json();
      if (ctrl.signal.aborted || session !== state.session) return;
      state.suggestions = Array.isArray(questions) ? toChips(questions).slice(0, 3).map(({ q, label }) => ({ question: q, label })) : [];
      save();
      renderSuggestions(toChips(state.suggestions));
    } catch {
      if (!ctrl.signal.aborted) hideSuggestions();
    } finally {
      if (suggestController === ctrl) suggestController = null;
    }
  }

  function setStreaming(on) {
    els.console.classList.toggle("is-streaming", on);
    els.list.setAttribute("aria-busy", String(on));
    els.send.setAttribute("aria-label", on ? "Stop generating" : "Send");
    updateSendState();
  }
  const updateSendState = () => { els.send.disabled = !controller && !els.input.value.trim(); };

  async function send(text) {
    text = text.trim();
    if (!text || controller) return;

    state.messages.push({ role: "user", content: text });
    state.suggestions = [];
    suggestController?.abort();
    save();
    els.list.append(buildMessage({ role: "user", content: text }).wrap);
    hideSuggestions();
    els.input.value = "";
    autoGrow();
    // On touch devices, dismiss the keyboard on send so the full chat area is visible while reading the reply.
    if (!finePointer.matches) els.input.blur();
    scrollDown(true);

    // Bot placeholder with a live "agent trace"
    const bot = { role: "assistant", content: "" };
    const { wrap, col, body } = buildMessage(bot);
    body.remove();
    const trace = document.createElement("div");
    trace.className = "thinking";
    col.append(trace);
    els.list.append(wrap);

    let stepIdx = 0;
    const pushStep = () => {
      trace.querySelector(".is-active")?.classList.remove("is-active");
      const s = document.createElement("div");
      s.className = "thinking__step is-active";
      s.textContent = THINKING_STEPS[stepIdx] + "…";
      trace.append(s);
      scrollDown();
    };
    pushStep();
    const stepTimer = setInterval(() => {
      if (stepIdx < THINKING_STEPS.length - 1) { stepIdx++; pushStep(); }
    }, 750);

    let started = false;
    let frame = 0;
    const startBody = () => {
      if (started) return;
      started = true;
      clearInterval(stepTimer);
      trace.remove();
      body.classList.add("cursor");
      col.prepend(body);
    };
    const paint = () => {
      frame = 0;
      renderInto(body, bot.content, false);
      scrollDown();
    };

    controller = new AbortController();
    setStreaming(true);
    let aborted = false;

    try {
      const history = chatHistory();
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ messages: history }),
        signal: controller.signal,
      });
      if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

      const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += value;
        let idx;
        while ((idx = buf.indexOf("\n\n")) !== -1) {
          const raw = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          const line = raw.split("\n").find((l) => l.startsWith("data:"));
          if (!line) continue;
          const ev = JSON.parse(line.slice(5));
          if (ev.type === "delta") {
            startBody();
            bot.content += ev.text;
            if (!frame) frame = requestAnimationFrame(paint);
          } else if (ev.type === "tool" && ev.name === "offer_resume_download") {
            bot.tool = "resume";
          } else if (ev.type === "tool" && ev.name === "offer_interview_booking") {
            bot.tool = "booking-open";
          } else if (ev.type === "tool" && ev.name === "suggest_interview_booking") {
            bot.tool = "booking-suggest";
          } else if (ev.type === "error") {
            bot.error = !bot.content;
            bot.content += (bot.content ? "\n\n" : "") + `⚠️ ${ev.message}`;
          } else if (ev.type === "done") {
            bot.meta = ev;
          }
        }
      }
    } catch (err) {
      if (err.name === "AbortError") aborted = true;
      else {
        bot.error = !bot.content;
        bot.content += (bot.content ? "\n\n" : "") + "⚠️ Connection dropped somewhere between my neurons and your browser. Try again?";
      }
    } finally {
      clearInterval(stepTimer);
      cancelAnimationFrame(frame);
      controller = null;
      setStreaming(false);

      if (!bot.content && bot.tool === "resume") bot.content = "Here you go — fresh off the build pipeline 👇";
      if (!bot.content && bot.tool === "booking-open") bot.content = "Happy to chat! Pick one of the available 30-minute slots below 👇";
      if (!bot.content) bot.content = "_(stopped)_";
      state.messages.push(bot);
      save();
      wrap.replaceWith(buildMessage(bot).wrap);
      if (bot.meta) els.last.textContent = `${(bot.meta.latency_ms / 1000).toFixed(2)}s`;
      scrollDown(true);
      // On touch screens, focusing would pop the keyboard over the answer the user is about to read.
      if (finePointer.matches) els.input.focus({ preventScroll: true });
      // Only a cleanly finished answer without an interview booking card gets follow-up chips.
      const isBookingCard = bot.tool === "booking-open" || bot.tool === "booking-suggest";
      if (!aborted && !bot.error && !isBookingCard && bot.meta && state.messages.at(-1) === bot) loadSuggestions();
    }
  }

  /* Composer: field-sizing: content auto-grows; small fallback for older browsers */
  const supportsFieldSizing = CSS.supports("field-sizing", "content");
  function autoGrow() {
    if (supportsFieldSizing) return;
    const ta = els.input;
    ta.style.height = "auto";
    ta.style.height = Math.min(ta.scrollHeight, 160) + "px";
  }

  els.input.addEventListener("input", () => { autoGrow(); updateSendState(); });
  els.input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      // keyCode 229 = an IME (Japanese/Chinese/Korean…) is confirming a candidate — Safari clears isComposing too early
      if (e.isComposing || e.keyCode === 229) return;
      els.form.requestSubmit();
    }
  });
  els.form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (controller) controller.abort();
    else send(els.input.value);
  });
  els.suggestions.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-q]");
    if (b) send(b.dataset.q);
  });
  els.reset.addEventListener("click", () => {
    controller?.abort();
    suggestController?.abort();
    state = newState(state.messages[0]?.content);
    save();
    renderAll();
    els.last.textContent = "—";
    if (finePointer.matches) els.input.focus();
  });

  /* ───────────── Intro video modal (avatar + Watch Intro button) ───────────── */
  const introTriggers = document.querySelectorAll("[data-open-intro]");
  const introModal = $("#introModal");
  const introVideo = $("#introVideo");
  if (introTriggers.length && introModal && introVideo) {
    const openIntro = () => {
      if (!finePointer.matches) els.input.blur(); // drop mobile keyboard so the video gets the full viewport
      introModal.showModal();
      introVideo.currentTime = 0;
      introVideo.play().catch(() => {});
    };
    introTriggers.forEach((btn) => btn.addEventListener("click", openIntro));
    introModal.addEventListener("close", () => {
      introVideo.pause();
      introVideo.currentTime = 0;
      introModal.returnValue = "";
    });
    // Fallback for browsers without native <dialog closedby="any"> light-dismiss (e.g. Safari)
    if (!("closedBy" in HTMLDialogElement.prototype)) {
      const outside = (e) => {
        const r = introModal.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      let pressedOutside = false;
      introModal.addEventListener("pointerdown", (e) => { pressedOutside = outside(e); });
      introModal.addEventListener("pointerup", (e) => { if (pressedOutside && outside(e)) introModal.close(); });
    }
  }

  fetch("/api/health")
    .then((r) => r.json())
    .then(() => { els.model.textContent = "online"; })
    .catch(() => { els.model.textContent = "offline"; });

  // Libraries are deferred; re-render once they're available so markdown is pretty.
  addEventListener("DOMContentLoaded", () => {
    renderAll();
    updateSendState();
    if (!reduceMotion) { startCircuit(); startTyping(); }
    if (finePointer.matches) els.input.focus({ preventScroll: true });
  });
})();
