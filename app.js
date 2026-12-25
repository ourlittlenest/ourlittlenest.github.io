/* Nestflix. Everything on the site is driven by memories.json. */
(() => {
  "use strict";
  // site version from index.html's app.js?v=..., set by the data step, so memories.json is fetched fresh after updates
  const SITE_V = (document.currentScript && new URL(document.currentScript.src).searchParams.get("v")) || "";
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const store = {
    get(k, d) { try { const v = localStorage.getItem("nestflix:" + k); return v ? JSON.parse(v) : d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem("nestflix:" + k, JSON.stringify(v)); } catch {} },
  };
  const finePointer = matchMedia("(hover: hover) and (pointer: fine)").matches;

  let DATA, ITEMS = [], BY_ID = {}, PROFILE = null;

  /* ------------------------------------------------------------ icons */
  const ICON = {
    play: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M6 4l15 8-15 8z"/></svg>',
    info: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><path d="M12 11v6M12 7.5v.5" stroke-linecap="round"/></svg>',
    plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14" stroke-linecap="round"/></svg>',
    check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><path d="M5 12.5l4.5 4.5L19 7.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    heart: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20s-7-4.4-7-10a4 4 0 017-2.6A4 4 0 0119 10c0 5.6-7 10-7 10z" stroke-linejoin="round"/></svg>',
    heartOn: '<svg viewBox="0 0 24 24" fill="#e50914" stroke="#e50914" stroke-width="2"><path d="M12 20s-7-4.4-7-10a4 4 0 017-2.6A4 4 0 0119 10c0 5.6-7 10-7 10z" stroke-linejoin="round"/></svg>',
    down: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M6 9l6 6 6-6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    muted: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 9h4l5-4v14l-5-4H4z" stroke-linejoin="round"/><path d="M17 9l5 6M22 9l-5 6" stroke-linecap="round"/></svg>',
    sound: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 9h4l5-4v14l-5-4H4z" stroke-linejoin="round"/><path d="M16.5 8.5a5 5 0 010 7M19 6a8.5 8.5 0 010 12" stroke-linecap="round"/></svg>',
    bell: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 16V11a6 6 0 0112 0v5l2 2H4zM10 20a2 2 0 004 0" stroke-linejoin="round"/></svg>',
  };

  /* ------------------------------------------------------------ birds (original art) */
  const BIRD_COLORS = {
    blue: { bg: "#1f6fd1", body: "#8fd3ff", belly: "#e9f7ff", wing: "#4aa8e8" },
    pink: { bg: "#d94f8c", body: "#ffb3cf", belly: "#fff0f5", wing: "#ff7fae" },
    yellow: { bg: "#e0a100", body: "#ffe066", belly: "#fffbe0", wing: "#ffc933" },
    green: { bg: "#2f9e5a", body: "#9be3a8", belly: "#effff2", wing: "#5cc779" },
    purple: { bg: "#6d4bd1", body: "#c9b5ff", belly: "#f5f0ff", wing: "#9d82f0" },
  };
  function birdShape(c, x, y, s, flip, extra = "") {
    // a round little bird, facing right unless flipped
    const t = `translate(${x} ${y}) scale(${flip ? -s : s} ${s})`;
    return `<g transform="${t}">
      <path d="M-30 6 L-46 -2 L-44 14 Z" fill="${c.wing}"/>
      <ellipse cx="0" cy="0" rx="32" ry="30" fill="${c.body}"/>
      <ellipse cx="6" cy="10" rx="20" ry="17" fill="${c.belly}"/>
      <ellipse cx="-8" cy="6" rx="15" ry="11" fill="${c.wing}" transform="rotate(-18 -8 6)"/>
      <path d="M-4 -28 q4 -12 12 -8 q-6 2 -6 9z" fill="${c.wing}"/>
      <circle cx="12" cy="-8" r="6.2" fill="#fff"/><circle cx="13.5" cy="-8" r="3.6" fill="#1a1a1a"/><circle cx="14.6" cy="-9.4" r="1.2" fill="#fff"/>
      <path d="M28 -4 L42 0 L28 5 Z" fill="#ffa53a"/>
      <ellipse cx="20" cy="4" rx="4" ry="2.4" fill="#ff8fab" opacity=".55"/>
      <path d="M-6 29 v7 M6 29 v7" stroke="#ffa53a" stroke-width="3" stroke-linecap="round"/>
      ${extra}
    </g>`;
  }
  function birdSVG(kind) {
    const wrap = (bg, inner) => `<svg viewBox="0 0 120 120" xmlns="http://www.w3.org/2000/svg"><rect width="120" height="120" fill="${bg}"/>${inner}</svg>`;
    if (kind === "pair") {
      const a = BIRD_COLORS.blue, b = BIRD_COLORS.pink;
      return wrap("#f08a24", `
        <path d="M60 22 c-5 -9 -17 -5 -14 4 c2 6 14 13 14 13 s12 -7 14 -13 c3 -9 -9 -13 -14 -4z" fill="#fff" opacity=".95"/>
        <path d="M8 104 q52 -12 104 0" stroke="#7a4a1c" stroke-width="5" fill="none" stroke-linecap="round"/>
        ${birdShape(a, 36, 74, .62, false)}${birdShape(b, 84, 74, .62, true)}`);
    }
    if (kind === "baby") {
      const c = BIRD_COLORS.yellow;
      return wrap("#2f9e5a", `
        ${birdShape(c, 60, 58, .72, false)}
        <path d="M18 70 q42 44 84 0 z" fill="#8a5a2b"/>
        <path d="M18 70 q42 44 84 0" fill="none" stroke="#6b421c" stroke-width="3"/>
        <path d="M24 76 q36 10 72 0 M28 84 q32 10 64 0 M36 92 q24 8 48 0" stroke="#b07a40" stroke-width="2.5" fill="none" stroke-linecap="round"/>
        <path d="M18 70 l-6 -6 M102 70 l6 -6 M30 66 l-4 -8 M92 66 l4 -8" stroke="#8a5a2b" stroke-width="3" stroke-linecap="round"/>`);
    }
    if (kind === "sleepy") {
      const c = BIRD_COLORS.pink;
      return `<svg viewBox="0 0 120 120" xmlns="http://www.w3.org/2000/svg">
        <path d="M14 96 q46 30 92 0 z" fill="#8a5a2b"/>
        <g transform="translate(60 72) scale(.75)">
          <ellipse cx="0" cy="0" rx="32" ry="30" fill="${c.body}"/><ellipse cx="6" cy="10" rx="20" ry="17" fill="${c.belly}"/>
          <ellipse cx="-8" cy="6" rx="15" ry="11" fill="${c.wing}" transform="rotate(-18 -8 6)"/>
          <path d="M6 -9 q6 5 12 0" stroke="#1a1a1a" stroke-width="2.6" fill="none" stroke-linecap="round"/>
          <path d="M28 -4 L40 0 L28 4 Z" fill="#ffa53a"/>
        </g>
        <text class="zz" x="86" y="34" font-family="Bebas Neue, Impact, sans-serif" font-size="22" fill="#fff">Z</text>
        <text class="zz" x="98" y="20" font-family="Bebas Neue, Impact, sans-serif" font-size="15" fill="#fff" style="animation-delay:.6s">z</text>
      </svg>`;
    }
    if (kind === "egg") {
      return `<svg viewBox="0 0 120 120" xmlns="http://www.w3.org/2000/svg">
        <path d="M20 96 q40 28 80 0 z" fill="#8a5a2b"/>
        <ellipse cx="60" cy="66" rx="26" ry="33" fill="#fbf3e4"/>
        <path d="M38 62 l8 -6 l7 7 l7 -8 l7 8 l7 -7 l8 6" stroke="#c9b8a0" stroke-width="2.4" fill="none" stroke-linejoin="round"/>
        <circle cx="50" cy="80" r="3" fill="#d9c9ad"/><circle cx="70" cy="74" r="2.4" fill="#d9c9ad"/>
      </svg>`;
    }
    const c = BIRD_COLORS[kind] || BIRD_COLORS.blue;
    return wrap(c.bg, `<path d="M8 100 q52 -10 104 0" stroke="rgba(0,0,0,.25)" stroke-width="5" fill="none" stroke-linecap="round"/>${birdShape(c, 58, 62, 1, false)}`);
  }

  // profile picture: the photo (it has its tiny bird drawn in, see tools/nestflix.py profiles), else the old bird drawing
  function avatarHTML(p) {
    return p.photo ? `<img class="avatar-photo" src="${esc(p.photo)}" alt="">` : birdSVG(p.bird);
  }

  /* ------------------------------------------------------------ logo */
  function renderLogos() {
    const name = (DATA?.site?.name || "NESTFLIX").toUpperCase();
    const n = name.length, mid = (n - 1) / 2;
    $$("[data-logo]").forEach((el) => {
      el.innerHTML = [...name].map((ch, i) => {
        const d = Math.abs(i - mid) / (mid || 1);         // 0 in the middle, 1 at the ends
        const sy = (0.86 + 0.16 * d * d).toFixed(3);       // ends taller, like a smile
        const ty = (-(1 - d * d) * 0.02).toFixed(3);
        const t = `translateY(${ty}em) scaleY(${sy})`;
        return `<span style="--t:${t};transform:${t};animation-delay:${i * 0.07}s">${esc(ch)}</span>`;
      }).join("");
      el.onclick = el.classList.contains("logo-nav") ? () => { closeModal(); window.scrollTo({ top: 0, behavior: "smooth" }); } : null;
    });
    // little bird perched on the big gate logo
    const big = $("#gate .logo-xl");
    if (big && !$(".gate-perch", big)) big.insertAdjacentHTML("beforeend", `<svg class="gate-perch" viewBox="-50 -45 100 90">${birdShape(BIRD_COLORS.pink, 0, 0, 1, true)}</svg>`);
  }

  /* ------------------------------------------------------------ sound */
  let AC;
  function tadum() {
    try {
      AC = AC || new (window.AudioContext || window.webkitAudioContext)();
      const t0 = AC.currentTime + 0.05;
      const master = AC.createGain(); master.gain.value = 0.9; master.connect(AC.destination);
      const thump = (t, f, len, vol) => {
        const o = AC.createOscillator(), g = AC.createGain();
        o.type = "sine"; o.frequency.setValueAtTime(f * 1.9, t); o.frequency.exponentialRampToValueAtTime(f, t + 0.12);
        g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(vol, t + 0.015); g.gain.exponentialRampToValueAtTime(0.0001, t + len);
        o.connect(g).connect(master); o.start(t); o.stop(t + len + 0.05);
        const o2 = AC.createOscillator(), g2 = AC.createGain();  // a bit of body
        o2.type = "triangle"; o2.frequency.setValueAtTime(f * 2, t);
        g2.gain.setValueAtTime(0.0001, t); g2.gain.exponentialRampToValueAtTime(vol * 0.25, t + 0.02); g2.gain.exponentialRampToValueAtTime(0.0001, t + len * 0.6);
        o2.connect(g2).connect(master); o2.start(t); o2.stop(t + len);
      };
      thump(t0, 62, 0.5, 0.9);
      thump(t0 + 0.42, 49, 1.9, 1.0);
      // and a tiny tweet
      const chirp = (t) => {
        const o = AC.createOscillator(), g = AC.createGain();
        o.type = "sine"; o.frequency.setValueAtTime(2600, t); o.frequency.exponentialRampToValueAtTime(4200, t + 0.07);
        g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.12, t + 0.01); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.09);
        o.connect(g).connect(master); o.start(t); o.stop(t + 0.1);
      };
      chirp(t0 + 1.55); chirp(t0 + 1.68);
    } catch {}
  }

  /* ------------------------------------------------------------ data */
  function hash(s) { let h = 2166136261; for (const c of String(s)) { h ^= c.charCodeAt(0); h = Math.imul(h, 16777619); } return h >>> 0; }
  function prepare() {
    const s = DATA.series || {};
    ITEMS = [];
    (s.seasons || []).forEach((season) => (season.episodes || []).forEach((ep) => {
      ITEMS.push({ ...ep, type: "episode", season: season.number, seasonLabel: season.label || "" });
    }));
    (DATA.movies || []).forEach((m) => ITEMS.push({ ...m, type: "movie" }));
    ITEMS.forEach((it) => {
      it.tags = it.tags || [];
      it.match = it.match || 90 + (hash(it.id) % 10);
      it.thumb = it.thumb || it.poster || "";
      BY_ID[it.id] = it;
    });
  }
  const year = (it) => (it.date || "").slice(0, 4) || DATA.series?.year || "";
  const epLabel = (it) => it.type === "episode" ? `S${it.season}:E${it.episode}` : "";
  const seriesTitle = () => DATA.series?.title || "Our Series";
  const genresOf = (it) => {
    const map = { atlanta: "Romance", "winston-salem": "Romance", durham: "Romance", summer: "Feel-Good", jersey: "Holiday", favorites: "Award-Winning" };
    const g = it.tags.map((t) => map[t]).filter(Boolean);
    return [...new Set(g.length ? g : DATA.series?.genres || ["Romance"])].slice(0, 3);
  };
  const episodesInOrder = () => ITEMS.filter((i) => i.type === "episode");
  function nextEpisode(it) {
    if (it.type !== "episode") return null;
    const eps = episodesInOrder(); const i = eps.findIndex((e) => e.id === it.id);
    return eps[i + 1] || null;
  }
  const imgFor = (it, kind = "thumb") => (kind === "poster" ? it.poster || it.thumb : it.thumb || it.poster) || "";
  const imgTag = (src, alt = "") => src ? `<img src="${esc(src)}" alt="${esc(alt)}" loading="lazy">` : "";

  /* ------------------------------------------------------------ views */
  function show(id) {
    $$(".view").forEach((v) => v.classList.toggle("active", v.id === id));
    window.scrollTo(0, 0);
  }

  function initGate() {
    const site = DATA.site || {};
    $("#gate-tagline").textContent = site.tagline || "";
    const pass = $("#gate-pass"), hint = $("#gate-hint");
    // only a SHA-256 hash of the password is stored (site.passwordHash), never the password itself
    const want = String(site.passwordHash || "").trim().toLowerCase();
    if (want) {
      pass.hidden = false;
      if (site.passwordHint) { hint.textContent = site.passwordHint; hint.hidden = false; }
    }
    $("#gate-form").onsubmit = async (e) => {
      e.preventDefault();
      if (want) {
        let got = "";
        try { got = await sha256(pass.value.trim().toLowerCase()); } catch { got = ""; }
        if (got !== want) {
          $("#gate-error").textContent = "Nope. Try again, birdbrain.";
          pass.value = ""; pass.focus(); return;
        }
      }
      playIntro();
    };
  }

  // hex SHA-256 with the browser's built-in crypto (works on https and localhost)
  async function sha256(text) {
    const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
    return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
  }

  function playIntro() {
    show("intro");
    const intro = $("#intro");
    intro.classList.remove("play"); void intro.offsetWidth; intro.classList.add("play");
    tadum();
    setTimeout(() => { intro.classList.remove("play"); showProfiles(); }, 3200);
  }

  function showProfiles() {
    const grid = $("#profiles-grid");
    grid.innerHTML = (DATA.profiles || []).map((p, i) => `
      <button class="profile" data-i="${i}"><div class="avatar">${avatarHTML(p)}</div><span>${esc(p.name)}</span></button>`).join("");
    $$(".profile", grid).forEach((b) => b.onclick = () => openProfile(DATA.profiles[+b.dataset.i]));
    const note = $(".manage-note") || (() => { const p = document.createElement("p"); p.className = "manage-note"; $("#profiles").appendChild(p); return p; })();
    note.textContent = "";
    $("#manage-btn").onclick = () => { note.textContent = "Profiles are locked. This nest is already perfect."; };
    show("profiles");
  }

  function openProfile(p) {
    PROFILE = p;
    $("#nav-avatar").innerHTML = avatarHTML(p);
    $("#nav-avatar").onclick = () => { closeModal(); showProfiles(); };
    renderHero(); renderRows();
    show("browse");
  }

  /* ------------------------------------------------------------ hero */
  let heroVideo, heroPick;
  function heroItem() {
    if (BY_ID[PROFILE?.hero]) return BY_ID[PROFILE.hero];
    // pick a random favorite once per page load, so it doesn't change when you switch profiles
    if (heroPick === undefined) {
      const favs = ITEMS.filter((i) => i.tags.includes("favorites"));
      heroPick = favs.length ? favs[Math.floor(Math.random() * favs.length)] : null;
    }
    return heroPick || BY_ID[DATA.hero] || ITEMS[0];
  }
  function renderHero() {
    const it = heroItem(), hero = $("#hero");
    if (!it) { hero.innerHTML = ""; return; }
    const isEp = it.type === "episode";
    const s = DATA.series || {};
    const title = isEp ? seriesTitle() : it.title;
    const sub = isEp ? `${epLabel(it)} "${it.title}"` : "";
    const desc = isEp ? (it.description || s.description) : it.description;
    hero.innerHTML = `
      <div class="hero-media">${imgTag(imgFor(it), title)}${it.video ? `<video muted playsinline loop preload="none" src="${esc(it.video)}"></video>` : ""}</div>
      <div class="hero-info">
        <div class="original"><span class="n-badge">N</span>${isEp ? "SERIES" : "FILM"}</div>
        <h1 class="hero-title">${esc(title)}</h1>
        ${sub ? `<div class="hero-sub">${esc(sub)}</div>` : ""}
        <p class="hero-desc">${esc(desc)}</p>
        <div class="hero-btns">
          <button class="btn btn-white" data-act="play">${ICON.play} Play</button>
          <button class="btn btn-gray" data-act="info">${ICON.info} More Info</button>
        </div>
      </div>
      <div class="hero-side">
        ${it.video ? `<button class="round-btn" data-act="mute" aria-label="Toggle sound">${ICON.muted}</button>` : ""}
        <div class="maturity">${esc(it.rating || s.rating || "PG")}</div>
      </div>`;
    $('[data-act="play"]', hero).onclick = () => play(it);
    $('[data-act="info"]', hero).onclick = () => openModal(it);
    heroVideo = $("video", hero);
    if (heroVideo) {
      setTimeout(() => {
        if (!heroVideo.isConnected) return;
        heroVideo.play().then(() => heroVideo.classList.add("on")).catch(() => {});
      }, 1800);
      const mute = $('[data-act="mute"]', hero);
      mute.onclick = () => { heroVideo.muted = !heroVideo.muted; mute.innerHTML = heroVideo.muted ? ICON.muted : ICON.sound; };
    }
  }

  /* ------------------------------------------------------------ rows */
  function rowItems(row) {
    const pool = ITEMS;
    if (row.type === "continue") {
      const prog = store.get("progress", {});
      const started = pool.filter((i) => prog[i.id] > 0.02 && prog[i.id] < 0.97);
      if (started.length) return started.map((i) => ({ it: i, progress: prog[i.id] }));
      const recent = [...pool].sort((a, b) => (b.date || "").localeCompare(a.date || "")).slice(0, 4);
      return recent.map((i) => ({ it: i, progress: 0.2 + (hash(i.id) % 60) / 100 }));
    }
    if (row.type === "series") return pool.filter((i) => i.type === "episode").map((it) => ({ it }));
    if (row.type === "mylist") return store.get("mylist", []).map((id) => BY_ID[id]).filter(Boolean).map((it) => ({ it }));
    if (row.type === "comingSoon") return (DATA.comingSoon || []).map((c, i) => ({ soon: c, i }));
    const tags = String(row.tag || "").split(";").map((t) => t.trim()).filter(Boolean);
    let list = pool.filter((i) => i.tags.some((t) => tags.includes(t)));
    if (row.style === "top10") list = list.slice(0, 10);
    return list.map((it) => ({ it }));
  }

  function cardHTML(entry, row, idx) {
    if (entry.soon) {
      const c = entry.soon;
      return `<div class="card soon" data-soon="${entry.i}" tabindex="0">
        <div class="soon-egg">${birdSVG("egg")}</div>
        <div class="soon-inner"><div class="soon-when">${esc(c.when || "Coming Soon")}</div><div class="card-title" style="position:static">${esc(c.title)}</div></div></div>`;
    }
    const it = entry.it;
    if (row.style === "top10") {
      return `<div class="card top10" data-id="${esc(it.id)}" tabindex="0"><div class="num">${idx + 1}</div>
        <div class="poster">${imgTag(imgFor(it, "poster"), it.title)}<span class="mini-n">N</span></div></div>`;
    }
    const isNew = it.date && (Date.now() - new Date(it.date).getTime()) < 1000 * 60 * 60 * 24 * 60;
    const prog = entry.progress != null ? `<div class="progress"><i style="width:${Math.round(entry.progress * 100)}%"></i></div>` : "";
    const label = row.type === "series" || row.type === "continue" ? (it.type === "episode" ? `${epLabel(it)} ${it.title}` : it.title) : it.title;
    return `<div class="card${prog ? " with-progress" : ""}" data-id="${esc(it.id)}" tabindex="0">
      ${imgTag(imgFor(it), it.title)}<span class="mini-n">N</span>${isNew ? '<span class="tag">NEW</span>' : ""}
      <div class="card-title">${esc(label)}</div>${prog}</div>`;
  }

  function renderRows() {
    const rows = $("#rows");
    let defs = DATA.rows || [];
    const mylist = store.get("mylist", []);
    if (mylist.length && !defs.some((d) => d.type === "mylist")) defs = [defs[0], { title: "My List", type: "mylist" }, ...defs.slice(1)].filter(Boolean);
    rows.innerHTML = defs.map((row, r) => {
      const entries = rowItems(row);
      if (!entries.length) return "";
      const title = row.title.replace("{profile}", PROFILE?.name || "you");
      return `<section class="row" data-row="${r}" data-kind="${esc(row.type || row.style || "tag")}">
        <h2 class="row-title">${esc(title)}</h2>
        <div class="slider"><button class="arrow l" aria-label="Scroll left">&#8249;</button>
        <div class="track">${entries.map((e, i) => cardHTML(e, row, i)).join("")}</div>
        <button class="arrow r" aria-label="Scroll right">&#8250;</button></div></section>`;
    }).join("");
    $$(".row", rows).forEach((sec) => {
      const track = $(".track", sec);
      $(".arrow.l", sec).onclick = () => track.scrollBy({ left: -track.clientWidth * 0.9 });
      $(".arrow.r", sec).onclick = () => track.scrollBy({ left: track.clientWidth * 0.9 });
    });
    $$(".card[data-id]", rows).forEach((card) => {
      const it = BY_ID[card.dataset.id];
      card.onclick = () => { hidePreview(); openModal(it); };
      card.onkeydown = (e) => { if (e.key === "Enter") openModal(it); };
      if (finePointer) {
        card.onmouseenter = () => schedulePreview(card, it);
        card.onmouseleave = (e) => { if (!e.relatedTarget || !e.relatedTarget.closest?.("#preview")) cancelPreview(); };
      }
    });
    $$(".card[data-soon]", rows).forEach((card) => card.onclick = () => openSoon(DATA.comingSoon[+card.dataset.soon]));
  }

  /* ------------------------------------------------------------ hover preview */
  let pvTimer, pvVideoTimer;
  const preview = $("#preview");
  function schedulePreview(card, it) {
    clearTimeout(pvTimer);
    pvTimer = setTimeout(() => showPreview(card, it), 450);
  }
  function cancelPreview() { clearTimeout(pvTimer); hidePreview(); }
  function hidePreview() { clearTimeout(pvVideoTimer); preview.hidden = true; preview.innerHTML = ""; }
  function inList(id) { return store.get("mylist", []).includes(id); }
  function toggleList(id) {
    const l = store.get("mylist", []);
    const i = l.indexOf(id); i >= 0 ? l.splice(i, 1) : l.unshift(id);
    store.set("mylist", l);
    return i < 0;
  }
  function showPreview(card, it) {
    const r = card.getBoundingClientRect();
    const w = Math.max(r.width * 1.45, 300);
    let left = r.left + r.width / 2 - w / 2 + window.scrollX;
    left = Math.max(window.scrollX + 12, Math.min(left, window.scrollX + document.documentElement.clientWidth - w - 12));
    const top = r.top + window.scrollY - (w * 9 / 16 - r.height) / 2 - 20;
    preview.style.cssText = `left:${left}px;top:${top}px;width:${w}px`;
    preview.innerHTML = `
      <div class="preview-media">${imgTag(imgFor(it), it.title)}${it.video ? `<video muted playsinline loop preload="none" src="${esc(it.video)}"></video>` : ""}</div>
      <div class="preview-body">
        <div class="preview-btns">
          <button class="circle play" data-a="play" aria-label="Play">${ICON.play}</button>
          <button class="circle" data-a="list" aria-label="My List">${inList(it.id) ? ICON.check : ICON.plus}</button>
          <button class="circle" data-a="love" aria-label="Love">${ICON.heart}</button>
          <span class="spacer"></span>
          <button class="circle" data-a="more" aria-label="More info">${ICON.down}</button>
        </div>
        <div class="preview-title">${it.type === "episode" ? esc(`${epLabel(it)} ${it.title}`) : esc(it.title)}</div>
        <div class="meta"><span class="match">${it.match}% Match</span><span class="rating">${esc(it.rating || "PG")}</span>${it.minutes ? `<span>${it.minutes}m</span>` : ""}<span class="hd">HD</span></div>
        <div class="genres">${genresOf(it).map((g) => `<span>${esc(g)}</span>`).join("")}</div>
      </div>`;
    preview.hidden = false;
    preview.onmouseleave = () => hidePreview();
    $('[data-a="play"]', preview).onclick = () => { hidePreview(); play(it); };
    $('[data-a="more"]', preview).onclick = () => { hidePreview(); openModal(it); };
    $(".preview-media", preview).onclick = () => { hidePreview(); openModal(it); };
    $('[data-a="list"]', preview).onclick = (e) => { const on = toggleList(it.id); e.currentTarget.innerHTML = on ? ICON.check : ICON.plus; };
    $('[data-a="love"]', preview).onclick = (e) => { e.currentTarget.innerHTML = ICON.heartOn; };
    const v = $("video", preview);
    if (v) pvVideoTimer = setTimeout(() => v.play().then(() => { $("img", preview)?.remove(); }).catch(() => {}), 700);
  }

  /* ------------------------------------------------------------ modal */
  const wrap = $("#modal-wrap"), modal = $("#modal");
  function closeModal() {
    if (wrap.hidden) return;
    $$("video", modal).forEach((v) => v.pause());
    wrap.hidden = true; modal.innerHTML = ""; document.body.classList.remove("lock");
    heroVideo?.classList.contains("on") && heroVideo.play().catch(() => {});
  }
  wrap.addEventListener("click", (e) => { if (e.target === wrap) closeModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") { if (!$("#player").hidden) closePlayer(); else closeModal(); } });

  function openModal(it) {
    hidePreview();
    heroVideo?.pause();
    const s = DATA.series || {}, site = DATA.site || {};
    const isEp = it.type === "episode";
    const title = isEp ? seriesTitle() : it.title;
    const seasons = s.seasons || [];
    const desc = isEp ? s.description : it.description;
    const nSeasons = seasons.length;
    modal.innerHTML = `
      <div class="modal-head">${imgTag(imgFor(it), title)}${it.video ? `<video muted playsinline loop preload="none" src="${esc(it.video)}"></video>` : ""}
        <button class="modal-close" aria-label="Close">&#10005;</button>
        <div class="modal-headinfo">
          <div class="original"><span class="n-badge">N</span>${isEp ? "SERIES" : "FILM"}</div>
          <div class="hero-title">${esc(title)}</div>
          <div class="btns">
            <button class="btn btn-white" data-a="play">${ICON.play} ${isEp ? `Play ${epLabel(it)}` : "Play"}</button>
            <button class="circle" data-a="list" aria-label="My List">${inList(it.id) ? ICON.check : ICON.plus}</button>
            <button class="circle" data-a="love" aria-label="Love">${ICON.heart}</button>
          </div>
        </div>
      </div>
      <div class="modal-body">
        <div class="modal-cols">
          <div>
            <div class="meta modal-meta"><span class="match">${it.match}% Match</span><span>${esc(isEp ? s.year || year(it) : year(it))}</span>
              <span class="rating">${esc(isEp ? s.rating || "PG-13" : it.rating || "PG")}</span>
              ${isEp ? `<span>${nSeasons} Season${nSeasons === 1 ? "" : "s"}</span>` : it.minutes ? `<span>${it.minutes}m</span>` : ""}<span class="hd">HD</span></div>
            ${isEp && s.ratingNote ? `<div class="meta" style="margin:-6px 0 12px"><span class="rating">${esc(s.rating || "PG-13")}</span><span>${esc(s.ratingNote)}</span></div>` : ""}
            ${isEp ? `<p style="font-weight:700;margin-bottom:6px">${esc(epLabel(it))} "${esc(it.title)}"</p>` : ""}
            <p>${esc(isEp ? it.description || desc : desc)}</p>
            ${isEp && it.description && desc ? `<p style="margin-top:10px;color:#bbb">${esc(desc)}</p>` : ""}
            ${it.note ? `<section class="modal-note"><h3>A note from Justin</h3><p>${esc(it.note)}</p></section>` : ""}
          </div>
          <div class="modal-side">
            <div><b>Starring:</b> ${esc(site.starring || "Us")}</div>
            <div><b>Genres:</b> ${esc((isEp ? s.genres || genresOf(it) : genresOf(it)).join(", "))}</div>
            <div><b>This show is:</b> Cozy, Romantic, Heartfelt</div>
            ${site.creators ? `<div><b>Created by:</b> ${esc(site.creators)}</div>` : ""}
          </div>
        </div>
        ${isEp ? episodesHTML(it) : ""}
      </div>`;
    wrap.hidden = false; wrap.scrollTop = 0; document.body.classList.add("lock");
    $(".modal-close", modal).onclick = closeModal;
    $('[data-a="play"]', modal).onclick = () => play(it);
    $('[data-a="list"]', modal).onclick = (e) => { const on = toggleList(it.id); e.currentTarget.innerHTML = on ? ICON.check : ICON.plus; };
    $('[data-a="love"]', modal).onclick = (e) => { e.currentTarget.innerHTML = ICON.heartOn; };
    const v = $(".modal-head video", modal);
    if (v) setTimeout(() => v.isConnected && v.play().then(() => $(".modal-head img", modal)?.remove()).catch(() => {}), 900);
    if (isEp) wireEpisodes(it);
  }

  function episodesHTML(current) {
    const seasons = DATA.series?.seasons || [];
    return `<div class="ep-head"><h3>Episodes</h3>
      ${seasons.length > 1 ? `<select class="season-select">${seasons.map((s) => `<option value="${s.number}" ${s.number === current.season ? "selected" : ""}>Season ${s.number}${s.label ? ` (${esc(s.label)})` : ""}</option>`).join("")}</select>`
        : `<span style="font-size:18px;color:#ccc">Season ${current.season}</span>`}</div>
      <div class="ep-list"></div>`;
  }
  function wireEpisodes(current) {
    const list = $(".ep-list", modal), sel = $(".season-select", modal);
    const draw = (n) => {
      const eps = ITEMS.filter((i) => i.type === "episode" && i.season === n);
      list.innerHTML = eps.map((e) => `
        <div class="ep${e.id === current.id ? " current" : ""}" data-id="${esc(e.id)}">
          <div class="ep-num">${e.episode}</div>
          <div class="ep-thumb">${imgTag(imgFor(e), e.title)}<div class="ep-play">${ICON.play}</div></div>
          <div><div class="ep-top"><span>${esc(e.title)}</span><span>${e.minutes ? e.minutes + "m" : ""}</span></div>
          <div class="ep-desc">${esc(e.description)}</div></div>
        </div>`).join("");
      $$(".ep", list).forEach((row) => row.onclick = () => play(BY_ID[row.dataset.id]));
    };
    draw(current.season);
    if (sel) sel.onchange = () => draw(+sel.value);
  }

  function openSoon(c) {
    hidePreview(); heroVideo?.pause();
    const reminded = store.get("remind", []).includes(c.title);
    modal.innerHTML = `
      <div class="modal-head" style="background:linear-gradient(135deg,#3a1c0c,#1b1b1b 60%,#2b0d12)">
        <div style="position:absolute;right:8%;top:10%;width:30%">${birdSVG("egg")}</div>
        <button class="modal-close" aria-label="Close">&#10005;</button>
        <div class="modal-headinfo"><div class="soon-when" style="font-size:14px;margin-bottom:8px">${esc(c.when || "Coming Soon")}</div>
          <div class="hero-title">${esc(c.title)}</div>
          <div class="btns"><button class="btn btn-gray remind${reminded ? " on" : ""}">${reminded ? ICON.check + " Reminder Set" : ICON.bell + " Remind Me"}</button></div></div>
      </div>
      <div class="modal-body"><p style="font-size:17px;line-height:1.5">${esc(c.description || "")}</p></div>`;
    wrap.hidden = false; document.body.classList.add("lock");
    $(".modal-close", modal).onclick = closeModal;
    $(".remind", modal).onclick = (e) => {
      const l = store.get("remind", []); if (!l.includes(c.title)) l.push(c.title); store.set("remind", l);
      e.currentTarget.classList.add("on"); e.currentTarget.innerHTML = ICON.check + " Reminder Set";
    };
  }

  /* ------------------------------------------------------------ player */
  const player = $("#player"), video = $("#video");
  let current = null, autoChain = 0, nextTimer, idleTimer, progressSave = 0;

  function play(it, auto = false) {
    if (!it) return;
    closeModal(); hidePreview(); heroVideo?.pause();
    autoChain = auto ? autoChain + 1 : 0;
    current = it;
    clearInterval(nextTimer);
    $("#next-up").hidden = true; $("#still-nesting").hidden = true;
    const head = it.type === "episode" ? `<b>${esc(seriesTitle())}</b> ${esc(epLabel(it))} &ldquo;${esc(it.title)}&rdquo;` : `<b>${esc(it.title)}</b>`;
    $("#player-title").innerHTML = head;
    player.hidden = false; document.body.classList.add("lock");
    const hatch = $("#player-hatching");
    if (!it.video) {
      video.removeAttribute("src"); video.load(); video.style.visibility = "hidden";
      hatch.hidden = false;
      hatch.innerHTML = `${imgTag(imgFor(it))}${birdSVG("egg")}<h2>This episode is still hatching</h2><p style="color:#bbb">Check back soon.</p>`;
      $("#skip-intro").hidden = true;
      return;
    }
    hatch.hidden = true; video.style.visibility = "";
    video.src = it.video;
    const prog = store.get("progress", {})[it.id];
    video.onloadedmetadata = () => { if (prog > 0.02 && prog < 0.95 && !auto) video.currentTime = prog * video.duration; };
    video.play().catch(() => {});
    if (!auto && document.documentElement.requestFullscreen && finePointer) document.documentElement.requestFullscreen().catch(() => {});
    const skip = $("#skip-intro");
    skip.hidden = !(it.type === "episode" && !prog);
    skip.onclick = () => { video.currentTime = Math.min(video.currentTime + 3, (video.duration || 4) - 0.5); skip.hidden = true; };
    setTimeout(() => { if (current === it) skip.hidden = true; }, 6000);
    wake();
  }

  video.addEventListener("timeupdate", () => {
    if (!current || !video.duration) return;
    const now = Date.now();
    if (now - progressSave > 2000) {
      progressSave = now;
      const p = store.get("progress", {}); p[current.id] = video.currentTime / video.duration; store.set("progress", p);
    }
  });

  video.addEventListener("ended", () => {
    if (!current) return;
    $("#skip-intro").hidden = true;
    const p = store.get("progress", {}); p[current.id] = 1; store.set("progress", p);
    const nxt = nextEpisode(current);
    if (!nxt) { setTimeout(closePlayer, 1200); return; }
    const limit = DATA.site?.stillNestingAfter ?? 2;
    if (autoChain + 1 >= limit && limit > 0) { stillNesting(nxt); return; }
    let n = 6;
    const box = $("#next-up");
    const draw = () => {
      box.innerHTML = `${imgTag(imgFor(nxt))}<div class="nu-body"><div class="nu-label">Next Episode in ${n}</div>
        <div class="nu-title">${esc(epLabel(nxt))} ${esc(nxt.title)}</div>
        <div class="nu-btns"><button class="btn btn-white" data-a="go">${ICON.play} Play Now</button><button class="btn btn-gray" data-a="stop">Cancel</button></div></div>`;
      $('[data-a="go"]', box).onclick = () => play(nxt, true);
      $('[data-a="stop"]', box).onclick = () => { clearInterval(nextTimer); box.hidden = true; };
    };
    box.hidden = false; draw();
    nextTimer = setInterval(() => { n--; if (n <= 0) { clearInterval(nextTimer); play(nxt, true); } else draw(); }, 1000);
  });

  function stillNesting(nxt) {
    const box = $("#still-nesting");
    box.innerHTML = `${birdSVG("sleepy")}<h2>Are you still nesting?</h2>
      <p>You've been cuddled up for a while. No judgment. Honestly, same.</p>
      <div class="sn-btns"><button class="btn btn-white" data-a="go">Continue Nesting</button>
      <button class="btn btn-gray" data-a="back">Back to Browse</button></div>`;
    box.hidden = false;
    $('[data-a="go"]', box).onclick = () => { autoChain = 0; play(nxt, false); };
    $('[data-a="back"]', box).onclick = closePlayer;
  }

  function closePlayer() {
    video.pause(); video.removeAttribute("src"); video.load();
    clearInterval(nextTimer);
    player.hidden = true; document.body.classList.remove("lock");
    current = null;
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    if ($("#browse").classList.contains("active")) renderRows();  // refresh Continue Watching
  }
  $("#player-back").onclick = closePlayer;
  function wake() { player.classList.remove("idle"); clearTimeout(idleTimer); idleTimer = setTimeout(() => !video.paused && player.classList.add("idle"), 2800); }
  ["mousemove", "touchstart"].forEach((ev) => player.addEventListener(ev, wake, { passive: true }));

  /* ------------------------------------------------------------ nav */
  window.addEventListener("scroll", () => $("#nav").classList.toggle("solid", window.scrollY > 40), { passive: true });
  $$(".nav-links li").forEach((li) => li.onclick = () => {
    $$(".nav-links li").forEach((x) => x.classList.toggle("on", x === li));
    const go = li.dataset.go;
    if (go === "top") return window.scrollTo({ top: 0, behavior: "smooth" });
    const target = $(`.row[data-kind="${go}"]`) || $(".row");
    target && window.scrollTo({ top: target.getBoundingClientRect().top + window.scrollY - 80, behavior: "smooth" });
  });

  /* ------------------------------------------------------------ boot */
  fetch(`memories.json${SITE_V ? `?v=${SITE_V}` : ""}`, { cache: "no-cache" })
    .then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); })
    .then((d) => {
      DATA = d; prepare(); renderLogos(); initGate();
      document.title = (d.site?.name ? d.site.name.charAt(0) + d.site.name.slice(1).toLowerCase() : "Nestflix");
    })
    .catch(() => {
      renderLogos();
      document.body.innerHTML = `<div class="error-box"><h2 style="margin-bottom:12px">Couldn't load memories.json</h2>
        <p>If you opened index.html by double-clicking, browsers block that. Open a terminal in this folder and run
        <code>python -m http.server</code>, then visit <code>http://localhost:8000</code>.</p></div>`;
    });
})();
