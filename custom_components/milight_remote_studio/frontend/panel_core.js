const MBX_SVG_NS = "http://www.w3.org/2000/svg";
const normDeg = (deg) => (((Number(deg) || 0) % 360) + 360) % 360;
const ANALOG_ACTS = new Set(["brightness", "kelvin", "temperature", "hue", "saturation", "color_temp", "position", "tilt"]);
const ACT_TO_SVG = {
  on: ["on", "zone_on"],
  off: ["off", "zone_off"],
  set_white: ["set_white", "white"],
  night_mode: ["night_mode", "night", "60s"],
  mode: ["mode", "m"],
  mode_speed_up: ["mode_speed_up", "speed_up", "s+"],
  mode_speed_down: ["mode_speed_down", "speed_down", "s-"]
};
function mbxPolar(cx, cy, r, deg) {
  const rad = ((Number(deg) - 90) * Math.PI) / 180;
  return { x: cx + r * Math.cos(rad), y: cy + r * Math.sin(rad) };
}
function mbxWedgePath(cx, cy, rIn, rOut, startDeg, endDeg) {
  const p1 = mbxPolar(cx, cy, rOut, startDeg);
  const p2 = mbxPolar(cx, cy, rOut, endDeg);
  const p3 = mbxPolar(cx, cy, rIn, endDeg);
  const p4 = mbxPolar(cx, cy, rIn, startDeg);
  const large = Math.abs(endDeg - startDeg) > 180 ? 1 : 0;
  return `M ${p1.x.toFixed(2)} ${p1.y.toFixed(2)} A ${rOut} ${rOut} 0 ${large} 1 ${p2.x.toFixed(2)} ${p2.y.toFixed(2)} L ${p3.x.toFixed(2)} ${p3.y.toFixed(2)} A ${rIn} ${rIn} 0 ${large} 0 ${p4.x.toFixed(2)} ${p4.y.toFixed(2)} Z`;
}
function normTouchZones(raw) {
  const tz = (raw && typeof raw === "object") ? raw : {};
  const mk = (obj, defSeg) => ({
    enabled: Boolean(obj && obj.enabled),
    segments: Math.max(1, Math.min(12, Number((obj && obj.segments) || defSeg || 4))),
    offset_deg: Number((obj && obj.offset_deg) || 0),
    zone_mask: (obj && obj.zone_mask !== undefined && obj.zone_mask !== null) ? Number(obj.zone_mask) : 0xFFFF,
    labels: Array.isArray(obj && obj.labels) ? obj.labels.slice() : []
  });
  return {
    hue_ring: mk(tz.hue_ring, 6),
    cct_bar: mk(tz.cct_bar, 4),
    sat_bar: mk(tz.sat_bar, 4),
    bri_bar: mk(tz.bri_bar, 4)
  };
}
function __mlrsSyncMainPanelHoldUi(panelInst, _a0, _a1, _a2, _a3, _meta) {
  try {
    if (panelInst && typeof panelInst._updateYaml === "function") panelInst._updateYaml();
  } catch (_) {}
}
class MilightRemoteStudioPanel extends HTMLElement {
  constructor() {
    super();
    this._remotes = [];
    this._selHex = "0x125C";
    try {
      document.documentElement.setAttribute("data-mlrs-tier", "ha");
      const qRem = new URLSearchParams(window.location.search).get("remote");
      if (qRem) {
        const cleanQ = qRem.trim();
        this._selHex = cleanQ.toLowerCase().startsWith("0x") ? ("0x" + cleanQ.slice(2).toUpperCase()) : cleanQ.toUpperCase();
      }
    } catch (_) {}
    this._activeZones = {};
    this._selZone = 1;
    this._tapMod = "single";
    this._baseAct = "on";
    this._liveSend = true;
    this._localSuppress = {};
    this._lastTelemetry = {};
    this._analogState = {};
    this._calibrations = {}; // { "0x125C": { hueTopRaw, hueDir, sliders: { brightness:{min,max}, kelvin:{min,max}, saturation:{min,max} } } }
    this._calWizard = null;  // { step: 1..4, hex, hueTopRaw, sliderAct, sliderMinRaw }
    this._sendThrottle = { lastTs: 0, timer: null, pending: null };
    this._wsUnsub = null;
    this._overlayTheme = "standard"; // standard | high_contrast | accessibility
    this._podMaterial = "peelable_matte_vinyl"; // peelable_matte_vinyl | permanent_matte_vinyl | laminated_pet | die_cut_stencil
    this._customLabels = {};
    this._customIcons = {}; // { "0X4542": { "zone:1": "Lounge", "on": "All On" } }
  }
/* === MLRS_HA_HUB_OVERVIEW_METHODS_START === */
  _isZhLang() {
    try {
      const v = localStorage.getItem("mlrs_ui_lang_v1") || localStorage.getItem("mlrs_lang") || "";
      if (v) return String(v).toLowerCase().startsWith("zh");
    } catch (_) {}
    return false;
  }

  _setUiLang(langCode) {
    const isZh = String(langCode || "").toLowerCase().startsWith("zh");
    const normLang = isZh ? "zh-CN" : "en";
    try {
      localStorage.setItem("mlrs_ui_lang_v1", normLang);
      localStorage.setItem("mlrs_lang", isZh ? "zh" : "en");
      this._lang = isZh ? "zh" : "en";
      this._uiLang = normLang;
      if (typeof this._setLang === "function") { try { this._setLang(isZh ? "zh" : "en"); } catch (_) {} }
      if (typeof this._applyLang === "function") { try { this._applyLang(); } catch (_) {} }
      if (typeof this._applyI18n === "function") { try { this._applyI18n(); } catch (_) {} }
      const bEn = this.querySelector("#langEnBtn, [data-lang='en']");
      const bZh = this.querySelector("#langZhBtn, [data-lang='zh'], [data-lang='zh-CN']");
      if (isZh && bZh) { try { bZh.click(); } catch (_) {} }
      if (!isZh && bEn) { try { bEn.click(); } catch (_) {} }
      window.dispatchEvent(new CustomEvent("mlrs-lang-changed", { detail: { lang: normLang } }));
    } catch (_) {}
    this._applyOverviewStaticLabels();
    this._renderHubOverviewCards();
    if (typeof this._refreshStudioView === "function") {
      try { this._refreshStudioView(); } catch (_) {}
    }
  }

  _ovText(key, vars) {
    const zh = this._isZhLang();
    const DICT = {
      en: {
        brand: "\uD83C\uDFE0 Smart Home Studio",
        tab1: "💡 Overview",
        tab2: "\uD83C\uDF9B\uFE0F Remotes",
        tab3: "🩺 Remote Doctor",
        tab4: "🏠 3D Home",
        toolsBtn: "🧰 Tools ▾",
        topDoc: "🩺 Remote Doctor",
        stencilBtn: "🎨 Stencils",
        allOn: "☀️ All ON",
        allWarm: "🕯️ Warm",
        allOff: "⚫ All OFF",
        zonesHdr: "💡 Paired 2.4 GHz Bulb Zones",
        customGroupsHdr: "✨ Custom Multi-Zone Groups",
        loadingLights: "Loading live lights & areas from ESP32 Hub…",
        noZonesInArea: "No paired bulb zones in this area filter.",
        remotesTitle: "🎛️ Active Remotes & Stencil Panels",
        syncingRemotes: "Syncing registered remotes…",
        hubChip: "{ip} {ver}",
        mqttOk: "MQTT",
        mqttWait: "MQTT Wait",
        dualRf: "Dual-RF",
        singleRf: "2.4G RF",
        zonesOn: "{on}/{total} ON",
        hubRemotes: "{n} Remotes",
        allAreas: "All Areas ({n})",
        on: "ON",
        off: "OFF",
        bri: "Bri",
        cct: "CCT",
        night: "�� Night",
        modeRgb: "RGB+Sat",
        modeCct: "CCT",
        studioBtn: "🏠 Configure →",
        doctorBtn: "🩺 Doctor",
        peelLbl: "Peel",
        roleStencilReal: "◈ Stencil on Real {tgt}",
        roleStencilVirt: "◈ Stencil on Virtual {tgt}",
        roleRelay: "● RF Relay → {tgt}",
        roleMaster: "★ Zone Master ({n} Real Zones)",
        roleVirt: "● Virtual Smart Base",
        rolePhys: "● Physical RF → Smart Home",
        sumMaster: "Controls paired 2.4 GHz house light zones directly",
        sumStencil: "Peel slider previews bare hardware under custom stencil",
        sumRelay: "Hardware-relays RF presses to master bulb remote",
        sumSmart: "Dispatches multi-tap & slider events to Home Assistant",
        zonesUnit: "{n} zones"
      },
      zh: {
        brand: "MiBoxer 射频网关与工坊",
        tab1: "💡 网关总览",
        tab2: "🎛️ 遥控器工作台",
        tab3: "🩺 遥控器诊断",
        tab4: "🏠 3D 虚拟空间",
        toolsBtn: "🧰 工具箱 ▾",
        stencilBtn: "🎨 贴膜工坊",
        topDoc: "🩺 遥控器诊断",
        stencilBtn: "🎨 贴膜设计器",
        allOn: "☀️ 全开",
        allWarm: "🕯️ 全暖白",
        allOff: "⚫ 全关",
        zonesHdr: "💡 已配对 2.4 GHz 灯具分区",
        customGroupsHdr: "✨ 自定义多分区灯组",
        loadingLights: "正在从 ESP32 网关加载实时灯光与区域…",
        noZonesInArea: "当前区域筛选下暂无灯具分区。",
        remotesTitle: "🎛️ 已激活遥控器与定制贴膜面板",
        syncingRemotes: "正在同步已注册的遥控器…",
        hubChip: "{ip} {ver}",
        mqttOk: "MQTT正常",
        mqttWait: "MQTT待机",
        dualRf: "双射频",
        singleRf: "2.4G就绪",
        zonesOn: "{on}/{total} 开启",
        hubRemotes: "{n} 遥控器",
        allAreas: "全部区域 ({n})",
        on: "开启",
        off: "已关",
        bri: "亮度",
        cct: "色温",
        night: "🌙 夜灯",
        modeRgb: "全彩光",
        modeCct: "色温白光",
        studioBtn: "工坊 →",
        doctorBtn: "🩺 诊断",
        peelLbl: "揭膜",
        roleStencilReal: "◈ 实体面板贴膜 ({tgt})",
        roleStencilVirt: "◈ 虚拟底座贴膜 ({tgt})",
        roleRelay: "● 硬件射频转发 → {tgt}",
        roleMaster: "★ 主控灯具遥控 ({n} 个实体分区)",
        roleVirt: "● 虚拟智能底座",
        rolePhys: "● 实体射频 → 智能家居",
        sumMaster: "直接控制全屋已配对的 2.4 GHz 照明灯具分区",
        sumStencil: "拖动揭膜滑块可透视定制贴膜下方的实体触控面板",
        sumRelay: "通过网关射频直接硬件转发至主控灯具遥控器",
        sumSmart: "将单击/双击/长按与滑条事件实时发送至 Home Assistant",
        zonesUnit: "{n} 个分区"
      }
    };
    const tbl = zh ? DICT.zh : DICT.en;
    let out = tbl[key] || DICT.en[key] || key;
    if (vars) {
      Object.entries(vars).forEach(([k, v]) => { out = out.replace(`{${k}}`, String(v)); });
    }
    return out;
  }

  _translateAreaName(rawName, areaId) {
    if (!this._isZhLang()) return rawName;
    const MAP = {
      "indoor": "室内",
      "outdoor": "户外",
      "outdoor & fence": "户外与围栏",
      "outdoor_fence": "户外与围栏",
      "garden": "花园",
      "garage": "车库",
      "living room": "客厅",
      "bedroom": "卧室",
      "kitchen": "厨房",
      "upstairs": "楼上",
      "downstairs": "楼下",
      "unassigned": "未分配"
    };
    return MAP[String(rawName || "").trim().toLowerCase()] || MAP[String(areaId || "").trim().toLowerCase()] || rawName;
  }

  _translateRemoteDisplayName(rawName) {
    if (!this._isZhLang() || !rawName) return rawName;
    let s = String(rawName);
    const EXACT_REM = {
      "Main 8-Zone Remote": "主控 8 分区遥控器",
      "Wall B8 Remote": "墙面 B8 触控遥控面板",
      "Virtual B8 Base (Smart Home)": "虚拟 B8 底座（智能家居）"
    };
    if (EXACT_REM[s]) return EXACT_REM[s];
    return s.replace(/^\[Showcase\]\s*/i, "[示范] ").replace(/^\[Sample\]\s*/i, "[样板] ").replace(/^\[Virtual\]\s*/i, "[虚拟] ");
  }

  // Color math helpers matching Hub web2 computeLivingAura()
  _rgbToHsv(r, g, b) {
    const rf = (r ?? 255) / 255, gf = (g ?? 180) / 255, bf = (b ?? 100) / 255;
    const mx = Math.max(rf, gf, bf), mn = Math.min(rf, gf, bf), d = mx - mn;
    let h = 0;
    if (d > 0.0001) {
      if (mx === rf) h = ((gf - bf) / d) % 6;
      else if (mx === gf) h = (bf - rf) / d + 2;
      else h = (rf - gf) / d + 4;
      h = Math.round(h * 60);
      if (h < 0) h += 360;
    }
    const s = mx === 0 ? 0 : Math.round((d / mx) * 100);
    return { h, s, v: Math.round(mx * 100) };
  }

  _hsvToRgb(h, s, v = 100) {
    const sat = Math.max(0, Math.min(100, s)) / 100;
    const val = Math.max(0, Math.min(100, v)) / 100;
    const c = val * sat;
    const hh = (((h % 360) + 360) % 360) / 60;
    const x = c * (1 - Math.abs((hh % 2) - 1));
    let r1 = 0, g1 = 0, b1 = 0;
    if (hh < 1) [r1, g1, b1] = [c, x, 0];
    else if (hh < 2) [r1, g1, b1] = [x, c, 0];
    else if (hh < 3) [r1, g1, b1] = [0, c, x];
    else if (hh < 4) [r1, g1, b1] = [0, x, c];
    else if (hh < 5) [r1, g1, b1] = [x, 0, c];
    else [r1, g1, b1] = [c, 0, x];
    const m = val - c;
    return {
      r: Math.round((r1 + m) * 255),
      g: Math.round((g1 + m) * 255),
      b: Math.round((b1 + m) * 255)
    };
  }

  _kelvinStateToInfo(st) {
    // MiLight Hub exposes either kelvin (0..100 where 0=6500K cool, 100=2700K warm OR vice versa) or color_temp (153..370 mireds)
    let warmPct = 55;
    if (typeof st.color_temp === "number" && st.color_temp > 120) {
      warmPct = Math.round(((st.color_temp - 153) / (370 - 153)) * 100);
    } else if (typeof st.kelvin === "number") {
      warmPct = 100 - Math.max(0, Math.min(100, st.kelvin));
    }
    warmPct = Math.max(0, Math.min(100, warmPct));
    const k = Math.round(6500 - (warmPct / 100) * (6500 - 2700));
    // Warm amber -> neutral ivory -> cool sky tint
    const t = warmPct / 100;
    const r = Math.round(196 + t * (255 - 196));
    const g = Math.round(228 + (t < 0.5 ? t * 2 * (246 - 228) : (1 - (t - 0.5) * 2) * (246 - 186) + (186 - 228)));
    const b = Math.round(255 - t * (255 - 115));
    const zh = this._isZhLang();
    const name = k <= 3200 ? (zh ? "暖白" : "Warm") : (k >= 5200 ? (zh ? "冷白" : "Daylight") : (zh ? "自然白" : "Neutral"));
    return { warmPct, k, mireds: Math.round(153 + (warmPct / 100) * (370 - 153)), r, g, b, name };
  }

  _describeHueName(h, s) {
    const zh = this._isZhLang();
    if (s < 14) return zh ? "纯白" : "Pure White";
    const names = [
      [18, "Coral Red", "珊瑚红"], [42, "Amber", "琥珀橙"], [68, "Gold", "暖金"],
      [150, "Emerald", "翡翠绿"], [198, "Cyan", "天青"], [252, "Royal Blue", "皇家蓝"],
      [298, "Violet", "紫罗兰"], [342, "Rose", "玫瑰粉"], [361, "Crimson", "绯红"]
    ];
    for (const [lim, en, cn] of names) {
      if (h <= lim) return zh ? cn : en;
    }
    return zh ? "彩光" : "Color";
  }

  _computeTileAura(st) {
    const isOn = String(st.state || "").toUpperCase() === "ON";
    const level = typeof st.level === "number" ? Math.round(st.level) : (isOn ? 100 : 0);
    const isNight = String(st.bulb_mode || "").toLowerCase() === "night";
    const isRgb = !isNight && (String(st.color_mode || "").toLowerCase() === "rgb" || String(st.bulb_mode || "").toLowerCase() === "color") && Boolean(st.color);
    const cct = this._kelvinStateToInfo(st);
    const hsv = st. _optHsv
      ? st._optHsv
      : (st.color ? this._rgbToHsv(st.color.r, st.color.g, st.color.b) : { h: 32, s: isRgb ? 82 : 0 });
    const effH = hsv.h;
    const effS = isRgb ? hsv.s : 0;
    const rgb = isNight ? { r: 245, g: 158, b: 11 } : (isRgb ? this._hsvToRgb(effH, Math.max(18, effS), 100) : { r: cct.r, g: cct.g, b: cct.b });
    const swatchName = isNight ? (this._isZhLang() ? "夜灯" : "Night") : (isRgb ? this._describeHueName(effH, effS) : `${cct.k}K ${cct.name}`);
    const telem = !isOn
      ? this._ovText("off")
      : (isRgb ? `${level}% · H${effH}° S${effS}%` : `${level}% · ${cct.k}K`);
    return { isOn, level, isRgb, isNight, hsv: { h: effH, s: effS }, cct, rgb, swatchName, telem };
  }

  _bindHueCoin(coinEl, dotEl, initH, initS, onPreview, onCommit) {
    const putDot = (deg, satPct, rgbCss) => {
      // CSS conic-gradient(from 0deg): 0deg is 12 o'clock top, clockwise!
      const rad = ((deg - 90) * Math.PI) / 180;
      const rNorm = (Math.max(0, Math.min(100, satPct)) / 100) * 0.43; // max 43% radius so dot stays neatly inside rim
      const xPct = 50 + Math.cos(rad) * rNorm * 100;
      const yPct = 50 + Math.sin(rad) * rNorm * 100;
      dotEl.style.left = `${xPct.toFixed(1)}%`;
      dotEl.style.top = `${yPct.toFixed(1)}%`;
      if (rgbCss) dotEl.style.backgroundColor = rgbCss;
    };
    const initRgb = initS < 8 ? "#ffffff" : `hsl(${initH}, ${Math.max(35, initS)}%, 52%)`;
    putDot(initH, initS, initRgb);

    const pickFromEvent = (ev) => {
      const rect = coinEl.getBoundingClientRect();
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const dx = ev.clientX - cx;
      const dy = ev.clientY - cy;
      const dist = Math.hypot(dx, dy);
      const maxR = Math.max(1, rect.width / 2 - 2);
      const sat = Math.max(0, Math.min(100, Math.round((dist / maxR) * 100)));
      // Angle from 12 o'clock clockwise: atan2(dy, dx) is from 3 o'clock CW -> +90deg
      let deg = Math.round((Math.atan2(dy, dx) * 180) / Math.PI + 90);
      deg = ((deg % 360) + 360) % 360;
      return { h: deg, s: sat };
    };

    let dragging = false;
    coinEl.addEventListener("pointerdown", (ev) => {
      ev.stopPropagation();
      ev.preventDefault();
      dragging = true;
      try { coinEl.setPointerCapture(ev.pointerId); } catch (_) {}
      const { h, s } = pickFromEvent(ev);
      putDot(h, s, s < 12 ? "#ffffff" : `hsl(${h}, 95%, 52%)`);
      if (onPreview) onPreview(h, s);
    });
    coinEl.addEventListener("pointermove", (ev) => {
      if (!dragging) return;
      const { h, s } = pickFromEvent(ev);
      putDot(h, s, s < 12 ? "#ffffff" : `hsl(${h}, 95%, 52%)`);
      if (onPreview) onPreview(h, s);
    });
    const finish = (ev) => {
      if (!dragging) return;
      dragging = false;
      const { h, s } = pickFromEvent(ev);
      putDot(h, s, s < 12 ? "#ffffff" : `hsl(${h}, 95%, 52%)`);
      if (onCommit) onCommit(h, s);
    };
    coinEl.addEventListener("pointerup", finish);
    coinEl.addEventListener("pointercancel", () => { dragging = false; });
  }

  _applyOverviewStaticLabels() {

    /* [MLRS_HA_POLISH_RUNTIME_V3] */
    const rootNode = this.getRootNode ? this.getRootNode() : document;
    const styleHost = (rootNode && rootNode.head) ? rootNode.head : this;
    if (styleHost && !this.querySelector("#mlrsHaPolishV3Style") && !(document.getElementById("mlrsHaPolishV3Style"))) {
      const st = document.createElement("style");
      st.id = "mlrsHaPolishV3Style";
      st.textContent = `
        .app-shell button.ha-ws-tab,
        .app-shell button.ha-act-chip,
        .app-shell button#haToolsMenuBtn,
        .app-shell button.mlrs-cg-btn,
        .app-shell button.ha-area-pill,
        .app-shell button.ha-ov-chip-btn,
        .app-shell button.ha-pwr-pill {
          min-height: 34px !important;
          min-width: 36px !important;
          padding: 6px 11px !important;
          display: inline-flex !important;
          align-items: center !important;
          justify-content: center !important;
          white-space: nowrap !important;
        }
        .app-shell button.ha-lang-btn {
          min-height: 32px !important;
          min-width: 40px !important;
          padding: 5px 10px !important;
          font-size: 11.5px !important;
          display: inline-flex !important;
          align-items: center !important;
          justify-content: center !important;
          white-space: nowrap !important;
        }
        .app-shell button.ha-mode-tag,
        .app-shell button.ha-night-chip {
          min-height: 32px !important;
          min-width: 38px !important;
          padding: 4px 9px !important;
          font-size: 11px !important;
          display: inline-flex !important;
          align-items: center !important;
          justify-content: center !important;
        }
        .app-shell button.ha-sw-dot {
          width: 30px !important;
          height: 30px !important;
          min-width: 30px !important;
          min-height: 30px !important;
          padding: 0 !important;
          border-radius: 999px !important;
          border: 6px solid transparent !important;
          background-clip: padding-box !important;
          box-shadow: inset 0 0 0 1px rgba(15,23,42,0.28) !important;
          flex-shrink: 0 !important;
        }
        .app-shell .ha-micro-swatches {
          flex-wrap: wrap !important;
          gap: 2px !important;
        }
        .app-shell button.ha-tools-item {
          min-height: 36px !important;
          padding: 8px 12px !important;
          line-height: 1.25 !important;
        }
        .app-shell #haToolsDropdown.ha-tools-menu {
          box-sizing: border-box !important;
          overflow-y: auto !important;
          overscroll-behavior: contain !important;
          max-height: calc(100vh - 80px) !important;
        }
      `;
      this.appendChild(st);
    }

    const zh = this._isZhLang();
    const setTxt = (sel, key) => {
      const el = this.querySelector(sel);
      if (el) el.textContent = this._ovText(key);
    };
    setTxt("#haBrandTitle", "brand");
    setTxt("#haTabOverviewBtn", "tab1");
    setTxt("#haTabStudioBtn", "tab2");
    setTxt("#haTabDoctorBtn", "tab3");
    setTxt("#haTab3dRoomsBtn", "tab4");
    setTxt("#haToolsMenuBtn", "toolsBtn");
    setTxt("#haTopStencilBtn", "stencilBtn");
    setTxt("#openRemoteDoctorBtn", "topDoc");
    setTxt("#haDockOpenDoctorBtn", "topDoc");
    setTxt("#haQuickStencilBtn", "stencilBtn");
    setTxt("#haMasterAllOnBtn", "allOn");
    setTxt("#haMasterWarmBtn", "allWarm");
    setTxt("#haMasterOffBtn", "allOff");
    setTxt("#haZonesSectionHdr", "zonesHdr");
    setTxt("#haCustomGroupsHdr", "customGroupsHdr");
    setTxt("#haOvRemotesTitle", "remotesTitle");

    if (typeof this._renderHaColorGuide === "function") this._renderHaColorGuide();
    const enBtn = this.querySelector("#haLangEnBtn");
    const zhBtn = this.querySelector("#haLangZhBtn");
    if (enBtn) enBtn.classList.toggle("active", !zh);
    if (zhBtn) zhBtn.classList.toggle("active", zh);
  }

  _renderHaColorGuide() {
    const zh = this._isZhLang();
    const open = Boolean(this._haCgOpen);
    const btn = this.querySelector("#haColorGuideToggleBtn");
    const lbl = this.querySelector("#haColorGuideBtnLbl");
    const drw = this.querySelector("#haColorGuideDrawer");
    if (btn) {
      btn.classList.toggle("open", open);
      if (!btn._cgBound) {
        btn._cgBound = true;
        btn.onclick = () => {
          this._haCgOpen = !this._haCgOpen;
          try { localStorage.setItem("mlrs_color_guide_open_v1", this._haCgOpen ? "1" : "0"); } catch (_) {}
          this._renderHaColorGuide();
        };
      }
    }
    if (lbl) lbl.textContent = zh ? (open ? "颜色图例 ▴" : "颜色图例 ▾") : (open ? "Color Guide ▴" : "Color Guide ▾");
    if (!drw) return;
    drw.classList.toggle("open", open);
    drw.innerHTML = zh ? `
      <div class="mlrs-cg-grid">
        <div class="mlrs-cg-col">
          <div class="mlrs-cg-hdr"><span>1. 遥控器卡片角色配色</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-master">★ 主控网关</span><span>青色卡片 — 直接配对并控制实体 2.4 GHz 灯具分组。</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-sten-r">◈ 实体贴膜</span><span>靛紫卡片 — 贴有定制贴膜的物理触控面板（拖动 PEEL 滑块可透视原机）。</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-sten-v">⚡ 虚拟底座</span><span>洋红卡片 — 纯软件/桥接虚拟遥控面板，用于智能家居场景联动。</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-phys">📡 物理射频</span><span>天蓝卡片 — 实体手持或墙面射频遥控器，触发跨生态智能动作。</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-rfhot">射频脉冲</span><span>收到物理遥控 2.4 GHz 信号时，对应卡片边框会闪烁翠绿光环。</span></div>
        </div>
        <div class="mlrs-cg-col">
          <div class="mlrs-cg-hdr"><span>2. 灯具光环、模式与色盘</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-aura">动态光环</span><span>卡片渐变背景与边框实时映射灯具当前颜色与亮度百分比。</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-cct">CCT</span><span>琥珀标签代表色温白光模式（2700K–6500K），点击可切换彩光。</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-rgb">RGB+Sat</span><span>紫色标签代表全彩模式；2D 色盘中心为纯白，边缘为高饱和彩光。</span></div>
        </div>
        <div class="mlrs-cg-col">
          <div class="mlrs-cg-hdr"><span>3. 顶部遥测与信号状态点</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-master">● 网关 / MQTT</span><span>顶部绿点确认 ESP32 射频网关与 MQTT 消息总线实时在线。</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-rfhot">📡 2.4G / 💡 ON</span><span>实时显示双射频状态与当前全屋已开启的灯具分区数量。</span></div>
        </div>
      </div>` : `
      <div class="mlrs-cg-grid">
        <div class="mlrs-cg-col">
          <div class="mlrs-cg-hdr"><span>1. Remote Card Color Themes</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-master">★ Zone Master</span><span>Cyan card — directly paired to real 2.4 GHz house light bulbs.</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-sten-r">◈ Real Stencil</span><span>Indigo card — custom stencil on a physical touch panel (drag PEEL to inspect hardware).</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-sten-v">⚡ Virtual Base</span><span>Fuchsia card — software / bridge virtual remote for smart-home automation.</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-phys">📡 Physical RF</span><span>Sky-blue card — physical handheld/wall RF remote or relay triggering smart actions.</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-rfhot">RF Live Pulse</span><span>Emerald green border glow flashes whenever a live 2.4 GHz RF packet hits that remote.</span></div>
        </div>
        <div class="mlrs-cg-col">
          <div class="mlrs-cg-hdr"><span>2. Bulb Zone Auras & Controls</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-aura">Tile Glow</span><span>Card tint & border mirror the bulb's live color and brightness % (muted white when OFF).</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-cct">CCT</span><span>Warm-to-daylight white mode (2700K–6500K). Click pill to flip into RGB color mode.</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-rgb">RGB+Sat</span><span>Full color mode. On the 2D Color Coin, center = pure white, outer rim = 100% vivid color.</span></div>
        </div>
        <div class="mlrs-cg-col">
          <div class="mlrs-cg-hdr"><span>3. Header Telemetry & Signal Dots</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-master">● Hub / MQTT</span><span>Emerald dots confirm live ESP32 RF Hub firmware & MQTT broker connectivity.</span></div>
          <div class="mlrs-cg-row"><span class="mlrs-cg-sw c-rfhot">📡 2.4G / 💡 ON</span><span>Shows active 2.4 GHz transceiver mode and live count of powered-on bulb zones.</span></div>
        </div>
      </div>`;
  }

  _initHubOverviewWorkspace() {
    if (this._haCgOpen === undefined) {
      try { this._haCgOpen = localStorage.getItem("mlrs_color_guide_open_v1") === "1"; } catch (_) { this._haCgOpen = false; }
    }
    if (!this._haWorkspaceTab) this._haWorkspaceTab = "overview";
    if (!this._ovAreaFilter) this._ovAreaFilter = "all";
    if (!this._remPeelMap) this._remPeelMap = {};
    if (!this._hubDash) this._hubDash = { gateways: [], about: {}, studio_meta: {}, settings: {} };

    const tabOv = this.querySelector("#haTabOverviewBtn");
    const tabSt = this.querySelector("#haTabStudioBtn");
    const tabDoc = this.querySelector("#haTabDoctorBtn");
    const dockDoc = this.querySelector("#haDockOpenDoctorBtn");
    const topDoc = this.querySelector("#openRemoteDoctorBtn");
    const quickSten = this.querySelector("#haQuickStencilBtn");

    const launchDoctor = (initialHex) => {
      const fn = (window.MiLightRemoteStudio && window.MiLightRemoteStudio.openRemoteDoctorWizard) || window.openRemoteDoctorWizard;
      if (typeof fn === "function") {
        fn({ hass: this._hass, preloadedDash: this._hubDash, preloadedRemotes: this._remotes, hubUrl: (this._hubDash && this._hubDash.hub_url) || (this._getHubUrl ? this._getHubUrl() : ""),
          initialHex: initialHex || this._selHex || "",
          onClose: () => { this._loadHubOverviewData(); }
        });
      }
    };

    if (tabOv) tabOv.onclick = () => this._switchHaWorkspace("overview");
    if (tabSt) tabSt.onclick = () => this._switchHaWorkspace("studio");
    if (tabDoc) tabDoc.onclick = () => launchDoctor();
    const tab3d = this.querySelector("#haTab3dRoomsBtn");
    if (tab3d) tab3d.onclick = () => this._switchHaWorkspace("rooms3d");
    const launchHaStencilModal = () => {
      this._switchHaWorkspace("studio");
      setTimeout(() => {
        const sb = this.querySelector("#openHubStencilStudioBtn") || this.querySelector("#openHubStencilStudioBtn2") || this.querySelector("#openStudioBtn");
        if (sb) { sb.click(); return; }
        if (window.MiLightRemoteStudio && MiLightRemoteStudio.openFaciaDesigner && window.MiBoxerCatalog) {
          const rem = (this._remotes && this._remotes[0]) || { hex: "0x125C", name: "Lounge B8 Wall Panel", model: "B8" };
          const mod = MiBoxerCatalog.MODELS.find(m => m.id === (rem.visual_model || rem.model || "B8")) || MiBoxerCatalog.MODELS[0];
          MiLightRemoteStudio.openFaciaDesigner({ platform: "ha", model: mod, hexId: rem.hex || "0x125C", remoteName: rem.name || "B8 Panel" });
        }
      }, 55);
    };
    const topSten = this.querySelector("#haTopStencilBtn");
    if (topSten) topSten.onclick = () => launchHaStencilModal();
    const addHzBtn = this.querySelector("#haToolsAddHubZoneBtn");
    if (addHzBtn) addHzBtn.onclick = () => {
      const tm = this.querySelector("#haToolsDropdown"); if (tm) tm.classList.remove("open");
      if (window.openBigBrotherHubZoneModal) {
        window.openBigBrotherHubZoneModal({
          hubIp: this._hubIp || "192.168.7.121",
          isZh: (this._uiLang || "").startsWith("zh"),
          onSaved: () => { const rf = this.querySelector("#haRefreshLightsBtn"); if (rf) rf.click(); }
        });
      }
    };
    const addGrpTool = this.querySelector("#haToolsAddGroupBtn");
    if (addGrpTool) addGrpTool.onclick = () => {
      const tm = this.querySelector("#haToolsDropdown"); if (tm) tm.classList.remove("open");
      this._switchHaWorkspace("overview");
      setTimeout(() => { const cg = this.querySelector("#haComposeGroupBtn"); if (cg) cg.click(); }, 40);
    };
    const tabGrp = this.querySelector("#haTabGroupsBtn");
    if (tabGrp) tabGrp.onclick = () => {
      this._switchHaWorkspace("overview");
      const sh = this.querySelector(".app-shell"); if (sh) sh.setAttribute("data-ov-sub", "groups");
      const bOv = this.querySelector("#haTabOverviewBtn"); if (bOv) bOv.classList.remove("active");
      tabGrp.classList.add("active");
    };
    const bOvOrig = this.querySelector("#haTabOverviewBtn");
    if (bOvOrig) {
      const _prevOv = bOvOrig.onclick;
      bOvOrig.onclick = (ev) => {
        const sh = this.querySelector(".app-shell"); if (sh) sh.setAttribute("data-ov-sub", "zones");
        if (tabGrp) tabGrp.classList.remove("active");
        if (typeof _prevOv === "function") _prevOv(ev);
        else this._switchHaWorkspace("overview");
      };
    }
    const shInit = this.querySelector(".app-shell");
    if (shInit && !shInit.getAttribute("data-ov-sub")) shInit.setAttribute("data-ov-sub", "zones");
    // [MLRS_HA_TECH_IDS_WIRE_V1]
    this._applyHaTechIdsState = () => {
      let on = false;
      try { on = localStorage.getItem("mlrs_show_tech_ids_v1") === "1"; } catch (_) {}
      const sh = this.querySelector(".app-shell");
      if (sh) sh.setAttribute("data-show-hex", on ? "1" : "0");
      const lbl = this.querySelector("#haHexStateLbl");
      if (lbl) { lbl.textContent = on ? "ON" : "OFF"; lbl.style.color = on ? "#059669" : "#475569"; }
      // Tag any dynamically rendered 0x... span/code badges & swap 💡 Configure → on pure lighting remotes dock!
      this.querySelectorAll("#haOverviewWorkspace span, #haOverviewWorkspace code").forEach((el) => {
        if (el.children.length === 0) {
          const t = (el.textContent || "").trim();
          if (/^0x[0-9A-Fa-f]{3,4}(\s+Z\d+|\.{2,})?$/.test(t) || /^0x[0-9A-Fa-f]{4}\s*·/.test(t)) {
            el.setAttribute("data-hex-badge", "1");
          }
        }
      });
      this.querySelectorAll("#haLightingRemotesDock button, #haLightingRemotesDock span").forEach((b) => {
        if ((b.textContent || "").trim() === "🏠 Configure →") b.textContent = "💡 Configure →";
      });
    };
    this._toggleHaTechIds = () => {
      let cur = false;
      try { cur = localStorage.getItem("mlrs_show_tech_ids_v1") === "1"; } catch (_) {}
      const next = !cur;
      try { localStorage.setItem("mlrs_show_tech_ids_v1", next ? "1" : "0"); } catch (_) {}
      this._applyHaTechIdsState();
    };
    this._applyHaTechIdsState();
    /* [JITTER_FIX] Removed 800ms _haTechPoller setInterval — data-hex-badge is now stamped synchronously at render time! */
    this._wireHa3dWorkspaceControls();
    if (dockDoc) dockDoc.onclick = () => launchDoctor();
    if (topDoc) topDoc.onclick = () => launchDoctor();
    if (quickSten) quickSten.onclick = () => {
      const sb = this.querySelector("#openHubStencilStudioBtn") || this.querySelector("#openStudioBtn");
      if (sb) sb.click();
      else this._switchHaWorkspace("studio");
    };

    // Language buttons in unified bar
    const enBtn = this.querySelector("#haLangEnBtn");
    const zhBtn = this.querySelector("#haLangZhBtn");
    if (enBtn) enBtn.onclick = () => this._setUiLang("en");
    if (zhBtn) zhBtn.onclick = () => this._setUiLang("zh-CN");

    // Compact Tools dropdown menu
    const toolsBtn = this.querySelector("#haToolsMenuBtn");
    const toolsMenu = this.querySelector("#haToolsDropdown");
    if (toolsBtn && toolsMenu) {
      toolsBtn.onclick = (e) => {
        e.stopPropagation();
        const isOpen = toolsMenu.classList.toggle("open");
        if (isOpen) {
          toolsMenu.style.position = "fixed";
          toolsMenu.style.right = "auto";
          toolsMenu.style.bottom = "auto";
          const vw = window.innerWidth || 375;
          const vh = window.innerHeight || 667;
          const br = toolsBtn.getBoundingClientRect();
          const menuW = Math.min(300, vw - 16);
          toolsMenu.style.width = menuW + "px";
          toolsMenu.style.minWidth = "0px";
          let leftPx = Math.round(br.right - menuW);
          if (leftPx < 8) leftPx = 8;
          if (leftPx + menuW > vw - 8) leftPx = Math.max(8, vw - menuW - 8);
          let topPx = Math.round(br.bottom + 6);
          if (topPx < 8 || topPx > vh - 120) topPx = 56;
          const maxH = Math.max(160, vh - topPx - 10);
          toolsMenu.style.left = leftPx + "px";
          toolsMenu.style.top = topPx + "px";
          toolsMenu.style.maxHeight = maxH + "px";
          toolsMenu.style.overflowY = "auto";
        }
      };
      toolsMenu.querySelectorAll("[data-proxy-btn]").forEach((item) => {
        item.onclick = () => {
          toolsMenu.classList.remove("open");
          const targetId = item.getAttribute("data-proxy-btn");
          if (targetId !== "syncBtn") this._switchHaWorkspace("studio");
          const orig = this.querySelector("#" + targetId);
          if (orig) setTimeout(() => orig.click(), 30);
        };
      });
      const hubExt = this.querySelector("#haOpenHubExtBtn");
      if (hubExt) {
        hubExt.onclick = () => {
          toolsMenu.classList.remove("open");
          const u = (this._hubDash && this._hubDash.hub_url) || (this._getHubUrl && this._getHubUrl()) || "http://192.168.7.121";
          window.open(u, "_blank");
        };
      }
    }

    const refBtn = this.querySelector("#haRefreshLightsBtn");
    if (refBtn) refBtn.onclick = () => this._loadHubOverviewData(true);
    const allOnBtn = this.querySelector("#haMasterAllOnBtn");
    if (allOnBtn) allOnBtn.onclick = () => this._sendBulkOverviewLightCmd({ status: "ON" });
    const allWarmBtn = this.querySelector("#haMasterWarmBtn");
    if (allWarmBtn) allWarmBtn.onclick = () => this._sendBulkOverviewLightCmd({ status: "ON", command: "set_white", color_temp: 345 });
    const allOffBtn = this.querySelector("#haMasterOffBtn");
    if (allOffBtn) allOffBtn.onclick = () => this._sendBulkOverviewLightCmd({ status: "OFF" });

    if (!this._ovLangBound) {
      this._ovLangBound = true;
      this._lastKnownLang = this._isZhLang();
      window.addEventListener("mlrs-lang-changed", () => {
        this._applyOverviewStaticLabels();
        this._renderHubOverviewCards();
      });
      window.addEventListener("click", () => {
        const tm = this.querySelector("#haToolsDropdown");
        if (tm) tm.classList.remove("open");
        setTimeout(() => {
          const cur = this._isZhLang();
          if (cur !== this._lastKnownLang) {
            this._lastKnownLang = cur;
            this._applyOverviewStaticLabels();
            this._renderHubOverviewCards();
          }
        }, 45);
      });
    }

    this._applyOverviewStaticLabels();
    this._applyWorkspaceVisibility();
    this._loadHubOverviewData(false);

    if (!this._ovPollTimer) {
      this._ovPollTimer = setInterval(() => {
        if (this.isConnected && this._haWorkspaceTab === "overview") {
          this._loadHubOverviewData(false);
        }
      }, 6500);
    }
  }

  _wireHa3dWorkspaceControls() {
    const ws = this.querySelector("#ha3dRoomsWorkspace");
    if (!ws || ws.__wired3d) return;
    ws.__wired3d = true;
    this._ha3dPort = this._ha3dPort || "8588";
    this._ha3dAllLabels = (this._ha3dAllLabels !== false);
    const buildSrc = (embed) => {
      let host = (window.location && window.location.hostname) || "192.168.6.196";
      try {
        const cfgTwin = this.panel && this.panel.config && this.panel.config.twin_url;
        if (cfgTwin) {
          const u = new URL(cfgTwin);
          if (u.hostname && !/^(localhost|127\.0\.0\.1)$/i.test(u.hostname)) host = u.hostname;
        }
      } catch (_) {}
      const proto = (window.location && window.location.protocol) || "http:";
      const hx = encodeURIComponent(String(this._selHex || "").toUpperCase());
      return `${proto}//${host}:${this._ha3dPort}/?${embed ? "embed=1&" : ""}platform=ha&src=ha${this._ha3dAllLabels ? "&labels=all" : "&labels=smart"}&hex=${hx}`;
    };
    this._getHa3dUrl = buildSrc;
    ws.querySelectorAll(".ha3d-room-pill").forEach((b) => {
      b.onclick = () => {
        this._ha3dPort = b.getAttribute("data-port") || "8588";
        ws.querySelectorAll(".ha3d-room-pill").forEach((p) => {
          const on = p.getAttribute("data-port") === this._ha3dPort;
          p.style.background = on ? "#ea580c" : "#0f172a";
          p.style.borderColor = on ? "#ea580c" : "#475569";
        });
        const fr = this.querySelector("#ha3dRoomsFrame");
        if (fr) fr.src = buildSrc(true);
      };
    });
    const modeBtn = this.querySelector("#ha3dLabelsModeBtn");
    if (modeBtn) {
      modeBtn.onclick = () => {
        this._ha3dAllLabels = !this._ha3dAllLabels;
        modeBtn.textContent = this._ha3dAllLabels ? "🏷️ Labels: All Leader Lines" : "🏷️ Labels: Smart Hover Dots";
        const fr = this.querySelector("#ha3dRoomsFrame");
        if (fr) fr.src = buildSrc(true);
      };
    }
    const popBtn = this.querySelector("#ha3dPopExtBtn");
    if (popBtn) popBtn.onclick = () => window.open(buildSrc(false), "_blank");
  }

  _origSwitchHaWorkspace(mode, targetHex) {
    this._haWorkspaceTab = mode === "studio" ? "studio" : "overview";
    if (targetHex) {
      this._selHex = targetHex;
      if (typeof this._refreshStudioView === "function") {
        try { this._refreshStudioView(); } catch (_) {}
      }
    }
    this._applyWorkspaceVisibility();
    if (this._haWorkspaceTab === "studio" && typeof this._refreshStudioView === "function") {
      setTimeout(() => { try { this._refreshStudioView(); } catch (_) {} }, 30);
    } else {
      this._applyOverviewStaticLabels();
      this._renderHubOverviewCards();
    }
  }

  _switchHaWorkspace(tab) {
    const r3dPane = this.querySelector("#ha3dRoomsWorkspace");
    const b4 = this.querySelector("#haTab3dRoomsBtn");
    if (tab === "rooms3d") {
      this._origSwitchHaWorkspace("overview");
      this._haWorkspaceTab = "rooms3d";
      const ovPane = this.querySelector("#haOverviewWorkspace");
      if (ovPane) ovPane.style.display = "none";
      if (r3dPane) r3dPane.style.display = "block";
      const b1 = this.querySelector("#haTabOverviewBtn");
      const b2 = this.querySelector("#haTabStudioBtn");
      if (b1) b1.classList.remove("active");
      if (b2) b2.classList.remove("active");
      if (b4) b4.classList.add("active");
      this._wireHa3dWorkspaceControls();
      const fr = this.querySelector("#ha3dRoomsFrame");
      if (fr && (!fr.getAttribute("src") || fr.getAttribute("src") === "about:blank") && this._getHa3dUrl) {
        fr.src = this._getHa3dUrl((this._ha3dPort || "8588") === "8588");
      }
      return;
    }
    if (r3dPane) r3dPane.style.display = "none";
    if (b4) b4.classList.remove("active");
    return this._origSwitchHaWorkspace(tab);
  }

  _applyWorkspaceVisibility() {
    const isOv = (this._haWorkspaceTab || "overview") === "overview";
    const shell = this.querySelector(".app-shell");
    const ovEl = this.querySelector("#haOverviewWorkspace");
    const stEl = this.querySelector("#haStudioWorkspace");
    const tourEl = this.querySelector(".mlrs-tour-bar");
    if (shell) shell.classList.toggle("ov-active", isOv);
    if (ovEl) ovEl.style.display = isOv ? "grid" : "none";
    if (stEl) stEl.style.display = isOv ? "none" : "grid";
    if (tourEl) tourEl.style.display = isOv ? "none" : "";
    const tabOv = this.querySelector("#haTabOverviewBtn");
    const tabSt = this.querySelector("#haTabStudioBtn");
    if (tabOv) tabOv.classList.toggle("active", isOv);
    if (tabSt) tabSt.classList.toggle("active", !isOv);
  }

  async _loadHubOverviewData(showToast) {
    if (!this._hass || this._ovFetchInFlight) return;
    if (this._activePointerDragUntil && Date.now() < this._activePointerDragUntil && !showToast) return;
    this._ovFetchInFlight = true;
    try {
      const url = showToast ? "milight_remote_studio/hub_dashboard?force=1" : "milight_remote_studio/hub_dashboard";
      const res = await this._hass.callApi("GET", url);
      if (res && typeof res === "object") {
        const prev = this._hubDash || {};
        if ((!Array.isArray(res.gateways) || res.gateways.length === 0) && Array.isArray(prev.gateways) && prev.gateways.length > 0) {
          res.gateways = prev.gateways;
        }
        if ((!res.studio_meta || !Object.keys(res.studio_meta).length) && prev.studio_meta && Object.keys(prev.studio_meta).length) {
          res.studio_meta = prev.studio_meta;
        }
        if (Array.isArray(res.hub_remotes) && res.hub_remotes.length > 0) {
          this._remotes = res.hub_remotes.map((x, idx) => (typeof this._normalizeRemoteRecord === "function" ? this._normalizeRemoteRecord(x, idx) : x));
        } else if (Array.isArray(prev.hub_remotes) && prev.hub_remotes.length > 0) {
          res.hub_remotes = prev.hub_remotes;
        }
        const locks = this._optZoneLocks || {};
        const nowTs = Date.now();
        if (Array.isArray(res.gateways)) {
          res.gateways.forEach((g) => {
            const d = g && g.device;
            if (!d) return;
            const lk = locks[Number(d.device_id) + ":" + Number(d.group_id)];
            if (lk && lk.until > nowTs && lk.statePatch) {
              g.state = Object.assign({}, g.state || {}, lk.statePatch);
            }
          });
        }
        const elocks = this._optEntityLocks || {};
        if (Array.isArray(res.external_lights)) {
          res.external_lights.forEach((el) => {
            if (!el || !el.member_key) return;
            const elk = elocks[el.member_key];
            if (elk && elk.until > nowTs && elk.statePatch) {
              el.state = Object.assign({}, el.state || {}, elk.statePatch);
            }
          });
        }
        this._hubDash = res;
        this._applyOverviewStaticLabels();
        this._scheduleOverviewRender();
      }
    } catch (_) {} finally { this._ovFetchInFlight = false; }
  }

  _flashRemoteRfBorder(devIdNum) {
    const hx = "0X" + Number(devIdNum || 0).toString(16).toUpperCase().padStart(4, "0");
    const card = this.querySelector(`[data-dock-hex="${hx}"], [data-dock-hex="0x${hx.slice(2)}"]`);
    if (card) {
      card.classList.add("rf-hot");
      clearTimeout(card._rfT);
      card._rfT = setTimeout(() => card.classList.remove("rf-hot"), 1200);
    }
  }

  async _sendSingleLightCmd(gwItem, cmdObj, optHsv) {
    if (!this._hass || !gwItem || !gwItem.device) return;
    const d = gwItem.device;
    gwItem.state = gwItem.state || {};
    const prevOn = String(gwItem.state.state || "").toUpperCase() === "ON";
    const prevRgb = gwItem.state.color_mode === "rgb" || gwItem.state.bulb_mode === "color";
    if (cmdObj.status) gwItem.state.state = cmdObj.status;
    if (cmdObj.level !== undefined) { gwItem.state.level = cmdObj.level; gwItem.state.state = cmdObj.level > 0 ? "ON" : "OFF"; }
    if (cmdObj.color) {
      gwItem.state.color = cmdObj.color;
      gwItem.state.color_mode = "rgb";
      gwItem.state.bulb_mode = "color";
      gwItem.state.state = "ON";
      if (optHsv) gwItem.state._optHsv = optHsv;
    }
    if (cmdObj.command === "set_white" || cmdObj.color_temp !== undefined) {
      gwItem.state.color_mode = "color_temp";
      gwItem.state.bulb_mode = "white";
      gwItem.state.state = "ON";
      delete gwItem.state._optHsv;
      if (cmdObj.color_temp !== undefined) gwItem.state.color_temp = cmdObj.color_temp;
    }
    if (cmdObj.command === "night_mode") {
      gwItem.state.bulb_mode = "night";
      gwItem.state.state = "ON";
      gwItem.state.level = 5;
    }
    if (optHsv && cmdObj.color) { cmdObj = Object.assign({}, cmdObj, { hue: Math.round(optHsv.h), saturation: Math.round(optHsv.s) }); }
    this._lockZoneOptimistic(d.device_id, d.group_id, gwItem.state, 4500);
    this._scheduleOverviewRender();
    this._flashRemoteRfBorder(d.device_id);

    try {
      await this._hass.callApi("POST", "milight_remote_studio/hub_dashboard", {
        op: "light_cmd",
        device_id: d.device_id,
        device_type: d.device_type || "fut089",
        group_id: d.group_id,
        was_on: prevOn,
        was_rgb: prevRgb,
        command: cmdObj
      });
    } catch (_) {}
  }

  _lockZoneOptimistic(deviceId, groupId, statePatch, ms = 4000) {
    this._optZoneLocks = this._optZoneLocks || {};
    this._optZoneLocks[`${Number(deviceId)}:${Number(groupId)}`] = {
      until: Date.now() + ms,
      statePatch: { ...statePatch }
    };
  }

  _flattenNestedGroupKeys(cg, allGroups, visited) {
    const seen = visited || new Set();
    const gid = String((cg && cg.id) || (cg && cg.name) || "").toLowerCase();
    if (gid) {
      if (seen.has(gid)) return [];
      seen.add(gid);
    }
    const out = [];
    const added = new Set();
    const rawKeys = (cg && Array.isArray(cg.member_keys)) ? cg.member_keys : [];
    rawKeys.forEach((mk) => {
      const s = String(mk || "").trim();
      if (!s) return;
      if (s.toLowerCase().startsWith("group:")) {
        const refId = s.slice(6).trim().toLowerCase();
        const child = (Array.isArray(allGroups) ? allGroups : []).find(
          (g) => g && (String(g.id || "").toLowerCase() === refId || String(g.name || "").trim().toLowerCase() === refId)
        );
        if (child) {
          this._flattenNestedGroupKeys(child, allGroups, new Set(seen)).forEach((ck) => {
            if (!added.has(ck)) { added.add(ck); out.push(ck); }
          });
        }
      } else if (!added.has(s)) {
        added.add(s);
        out.push(s);
      }
    });
    return out;
  }

  _groupDependsOn(candidateGrp, targetIdLower, allGroups, visited) {
    if (!candidateGrp || !targetIdLower) return false;
    const cid = String(candidateGrp.id || candidateGrp.name || "").toLowerCase();
    if (cid === targetIdLower) return true;
    const seen = visited || new Set();
    if (seen.has(cid)) return false;
    seen.add(cid);
    const keys = Array.isArray(candidateGrp.member_keys) ? candidateGrp.member_keys : [];
    for (let i = 0; i < keys.length; i++) {
      const s = String(keys[i] || "").trim().toLowerCase();
      if (s.startsWith("group:")) {
        const ref = s.slice(6).trim();
        if (ref === targetIdLower) return true;
        const child = (allGroups || []).find((g) => g && (String(g.id || "").toLowerCase() === ref || String(g.name || "").trim().toLowerCase() === ref));
        if (child && this._groupDependsOn(child, targetIdLower, allGroups, new Set(seen))) return true;
      }
    }
    return false;
  }

  _resolveMemberRecord(mk, gws, extLights) {
    const s = String(mk || "").trim();
    if (s.toLowerCase().startsWith("entity:")) {
      const eid = s.slice(7).trim();
      const found = (Array.isArray(extLights) ? extLights : []).find((x) => x && (x.entity_id === eid || x.member_key === s));
      if (found) {
        return {
          kind: "entity",
          member_key: "entity:" + found.entity_id,
          entity_id: found.entity_id,
          name: found.name || found.entity_id,
          vendor: found.vendor || "HA Light",
          vendor_rgb: found.vendor_rgb || "99, 102, 241",
          state: found.state || { state: "OFF", level: 0 },
          ref: found
        };
      }
      const st = this._hass && this._hass.states ? this._hass.states[eid] : null;
      if (st) {
        const isOn = st.state === "on";
        const bri = st.attributes && st.attributes.brightness != null ? Math.max(1, Math.round((Number(st.attributes.brightness) / 255) * 100)) : (isOn ? 100 : 0);
        const rgbArr = st.attributes && st.attributes.rgb_color;
        return {
          kind: "entity",
          member_key: "entity:" + eid,
          entity_id: eid,
          name: (st.attributes && st.attributes.friendly_name) || eid,
          vendor: "HA Light",
          vendor_rgb: "99, 102, 241",
          state: {
            state: isOn ? "ON" : "OFF",
            level: bri,
            color_mode: Array.isArray(rgbArr) ? "rgb" : "color_temp",
            bulb_mode: Array.isArray(rgbArr) ? "color" : "white",
            color: Array.isArray(rgbArr) ? { r: rgbArr[0], g: rgbArr[1], b: rgbArr[2] } : undefined,
            color_temp: 250
          },
          ref: null
        };
      }
      return null;
    }
    const p = s.split(":");
    if (p.length === 3) {
      const hit = (Array.isArray(gws) ? gws : []).find((g) => g.device && Number(g.device.device_id) === Number(p[1]) && Number(g.device.group_id) === Number(p[2]));
      if (!hit) return null;
      return {
        kind: "rf",
        member_key: s,
        name: hit.device.alias || ("Z" + hit.device.group_id),
        vendor: "2.4G",
        vendor_rgb: "6, 182, 212",
        state: hit.state || {},
        ref: hit
      };
    }
    return null;
  }

  async _sendGroupLightCmd(memberKeys, cmdObj, optHsv) {
    if (!this._hass || !Array.isArray(memberKeys) || !memberKeys.length) return;
    const gws = (this._hubDash && this._hubDash.gateways) || [];
    const extLights = (this._hubDash && this._hubDash.external_lights) || [];
    const payload = Object.assign({}, cmdObj);
    if (payload.status && !payload.state) payload.state = payload.status;
    if (payload.state && !payload.status) payload.status = payload.state;
    if (optHsv && payload.color) {
      payload.hue = Math.round(Number(optHsv.h) || 0);
      payload.saturation = Math.round(Number(optHsv.s) || 100);
    }

    this._grpPreStates = this._grpPreStates || {};
    const grpKey = memberKeys.join("|");
    const preMap = this._grpPreStates[grpKey] || {};

    const targets = [];
    const entityTargets = [];

    memberKeys.forEach((mk) => {
      const s = String(mk || "").trim();
      if (s.toLowerCase().startsWith("entity:")) {
        const eid = s.slice(7).trim();
        if (eid) entityTargets.push(eid);
        return;
      }
      const p = s.split(":");
      if (p.length !== 3) return;
      const did = Number(p[1]), gid = Number(p[2]);
      const hit = gws.find((g) => g.device && Number(g.device.device_id) === did && Number(g.device.group_id) === gid);
      const k = did + ":" + gid;
      if (!preMap[k] && hit && hit.state) {
        preMap[k] = {
          was_on: String(hit.state.state || "").toUpperCase() === "ON",
          was_rgb: hit.state.color_mode === "rgb" || hit.state.bulb_mode === "color" || Boolean(hit.state._optHsv)
        };
      }
      const pre = preMap[k] || { was_on: false, was_rgb: true };
      targets.push({ device_type: p[0], device_id: did, group_id: gid, was_on: pre.was_on, was_rgb: pre.was_rgb });
    });
    this._grpPreStates[grpKey] = preMap;

    const byDev = {};
    targets.forEach((t) => {
      const dk = t.device_type + ":" + t.device_id;
      if (!byDev[dk]) byDev[dk] = { device_type: t.device_type, device_id: t.device_id, count: 0, any_off: false, any_rgb: false };
      byDev[dk].count += 1;
      if (!t.was_on) byDev[dk].any_off = true;
      if (t.was_rgb) byDev[dk].any_rgb = true;
    });
    const broadcastDevices = Object.values(byDev).filter((bd) => {
      const rt = String(bd.device_type || "").toLowerCase();
      const maxSlots = /fut089|b8/.test(rt) ? 8 : (/rgb_cct|fut092|fut096|cct|rgbw|b4|t4/.test(rt) ? 4 : 0);
      if (maxSlots <= 0) return false;
      const gids = new Set(targets.filter((t) => t.device_id === bd.device_id).map((t) => Number(t.group_id)));
      for (let s = 1; s <= maxSlots; s++) {
        if (!gids.has(s)) return false;
      }
      return true;
    });

    const applyMutState = (stObj) => {
      if (payload.status) stObj.state = payload.status;
      if (payload.level !== undefined) { stObj.level = payload.level; stObj.state = payload.level > 0 ? "ON" : "OFF"; }
      if (payload.color) {
        stObj.color = payload.color;
        stObj.hue = payload.hue;
        stObj.saturation = payload.saturation;
        stObj.color_mode = "rgb";
        stObj.bulb_mode = "color";
        stObj.state = "ON";
        if (optHsv) stObj._optHsv = optHsv;
      }
      if (payload.command === "set_white" || payload.color_temp !== undefined) {
        stObj.color_mode = "color_temp";
        stObj.bulb_mode = "white";
        stObj.state = "ON";
        delete stObj.color;
        delete stObj._optHsv;
        if (payload.color_temp !== undefined) stObj.color_temp = payload.color_temp;
      }
      if (payload.command === "night_mode") { stObj.bulb_mode = "night"; stObj.state = "ON"; stObj.level = 2; }
    };

    targets.forEach((t) => {
      this._flashRemoteRfBorder(t.device_id);
      const hit = gws.find((g) => g.device && Number(g.device.device_id) === t.device_id && Number(g.device.group_id) === t.group_id);
      if (hit) {
        hit.state = hit.state || {};
        applyMutState(hit.state);
        this._lockZoneOptimistic(t.device_id, t.group_id, hit.state, 6200);
      }
    });

    this._optEntityLocks = this._optEntityLocks || {};
    entityTargets.forEach((eid) => {
      const mk = "entity:" + eid;
      const elHit = extLights.find((x) => x && (x.entity_id === eid || x.member_key === mk));
      if (elHit) {
        elHit.state = elHit.state || {};
        applyMutState(elHit.state);
        this._optEntityLocks[mk] = { until: Date.now() + 6200, statePatch: Object.assign({}, elHit.state) };
      }
    });

    this._scheduleOverviewRender();

    this._grpCmdTimers = this._grpCmdTimers || {};
    if (this._grpCmdTimers[grpKey]) clearTimeout(this._grpCmdTimers[grpKey]);
    this._grpCmdTimers[grpKey] = setTimeout(async () => {
      delete this._grpPreStates[grpKey];
      try {
        await this._hass.callApi("POST", "milight_remote_studio/hub_dashboard", {
          op: "group_cmd",
          targets: targets,
          entity_targets: entityTargets,
          broadcast_devices: broadcastDevices,
          command: payload
        });
      } catch (_) {}
      setTimeout(() => {
        if (typeof this._loadHubOverviewData === "function") {
          try { this._loadHubOverviewData(false); } catch (_) {}
        }
      }, 950);
    }, 65);
  }

  _getCurrentCustomGroupsList() {
    const dash = this._hubDash || {};
    const gws = Array.isArray(dash.gateways) ? dash.gateways : [];
    const meta = dash.studio_meta || {};
    const house = meta._house_org || {};
    const raw = Array.isArray(house.custom_groups) ? house.custom_groups.slice() : [];
    const names = new Set(raw.map((g) => String((g && g.name) || "").trim().toLowerCase()));
    if (gws.length >= 2) {
      const outRe = /fence|garden|outdoor|patio|yard|deck|garage|balcony|gate|pool/i;
      const sorted = gws.slice().sort((a, b) => {
        const da = (a && a.device) || {}, db = (b && b.device) || {};
        return (Number(da.device_id || 0) - Number(db.device_id || 0)) || (Number(da.group_id || 0) - Number(db.group_id || 0));
      });
      const allMks = [], indoorMks = [];
      sorted.forEach((g) => {
        const d = (g && g.device) || {};
        const did = Number(d.device_id || 0), gid = Number(d.group_id || 0);
        const rt = String(d.device_type || d.remote_type || "fut089").toLowerCase();
        if (did > 0 && gid > 0) {
          const mk = rt + ":" + did + ":" + gid;
          allMks.push(mk);
          if (!outRe.test(String(d.alias || ""))) indoorMks.push(mk);
        }
      });
      if (allMks.length >= 2 && !names.has("all lights")) raw.unshift({ id: "sync_all_lights", name: "All Lights", icon: "✨", member_keys: allMks });
      if (indoorMks.length >= 2 && !names.has("indoor lights")) raw.unshift({ id: "sync_indoor_lights", name: "Indoor Lights", icon: "🏠", member_keys: indoorMks });
    }
    return raw;
  }

  _openGroupComposerModal(editGrp) {
    const zh = this._isZhLang();
    const dash = this._hubDash || {};
    const gws = Array.isArray(dash.gateways) ? dash.gateways : [];
    const extLights = Array.isArray(dash.external_lights) ? dash.external_lights : [];
    const allGroups = this._getCurrentCustomGroupsList();

    const prevModal = document.querySelector(".mlrs-gcm-backdrop");
    if (prevModal) prevModal.remove();

    const isEdit = Boolean(editGrp && editGrp.id);
    const grpId = isEdit ? String(editGrp.id) : ("grp_" + Date.now().toString(36));
    const initName = isEdit ? String(editGrp.name || "") : "";
    const initIcon = (editGrp && editGrp.icon) ? String(editGrp.icon) : "🏠";
    const selected = new Set(Array.isArray(editGrp && editGrp.member_keys) ? editGrp.member_keys.map(String) : []);

    const backdrop = document.createElement("div");
    backdrop.className = "mlrs-gcm-backdrop";

    const modal = document.createElement("div");
    modal.className = "mlrs-gcm-modal";
    modal.style.cssText = "width:min(700px,96vw);max-height:88vh;display:flex;flex-direction:column;background:var(--card-background-color,#ffffff);color:var(--primary-text-color,#0f172a);border-radius:16px;border:1px solid rgba(148,163,184,0.35);box-shadow:0 24px 50px rgba(15,23,42,0.35);overflow:hidden;";
    backdrop.appendChild(modal);

    const icons = ["🏠", "✨", "🛋️", "🛏️", "🍽️", "🌿", "🎬", "🌙", "💡", "🏢"];
    let curIcon = initIcon;

    const esc = (s) => String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

    modal.innerHTML =
      '<div class="mlrs-gcm-hdr">' +
        '<div>' +
          '<div style="font-size:15px;font-weight:800;">' + (isEdit ? (zh ? "✎ 编辑混合 / 嵌套灯光组" : "✎ Edit Hybrid / Nested Lighting Group") : (zh ? "✨ 新建混合 / 嵌套灯光组" : "✨ Compose Hybrid / Nested Lighting Group")) + '</div>' +
          '<div style="font-size:11.5px;color:#475569;margin-top:2px;">' + (zh ? "支持子分组嵌套（如楼下+楼上）及跨品牌智能灯具（MiBoxer 2.4G + WiZ + Tuya + Zigbee）同步控制" : "Combine nested sub-groups (e.g. Downstairs + Upstairs), MiBoxer 2.4 GHz zones, and HA lights (WiZ, Tuya, Zigbee, Matter)") + '</div>' +
        '</div>' +
        '<button type="button" id="gcmCloseTopBtn" style="border:none;background:rgba(148,163,184,0.18);border-radius:999px;width:28px;height:28px;cursor:pointer;font-weight:800;">✕</button>' +
      '</div>' +
      '<div class="mlrs-gcm-body">' +
        '<div style="display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;">' +
          '<div style="flex:1;min-width:210px;">' +
            '<div style="font-size:11px;font-weight:700;color:#475569;margin-bottom:4px;">' + (zh ? "分组名称" : "Group Name") + '</div>' +
            '<input type="text" id="gcmNameInput" value="' + esc(initName) + '" placeholder="' + (zh ? "例如：楼下灯光 / 客厅混合灯组" : "e.g. Downstairs Lights, Upstairs, Living Hybrid") + '" style="width:100%;box-sizing:border-box;padding:7px 11px;border-radius:9px;border:1px solid #cbd5e1;font-size:13px;font-weight:600;" />' +
          '</div>' +
          '<div>' +
            '<div style="font-size:11px;font-weight:700;color:#475569;margin-bottom:4px;">' + (zh ? "图标" : "Icon") + '</div>' +
            '<div id="gcmIconBar" style="display:flex;gap:4px;flex-wrap:wrap;"></div>' +
          '</div>' +
        '</div>' +
        '<div class="mlrs-gcm-sec">' +
          '<div class="mlrs-gcm-sec-t"><span>1. ' + (zh ? "嵌套子分组 (Group-in-Group)" : "Nested Sub-Groups (Group-in-Group)") + '</span><span style="font-weight:600;color:#2563eb;">' + (zh ? "自动防循环保护" : "Cycle-Safe DAG") + '</span></div>' +
          '<div class="mlrs-gcm-grid" id="gcmSubGroupsGrid"></div>' +
        '</div>' +
        '<div class="mlrs-gcm-sec">' +
          '<div class="mlrs-gcm-sec-t"><span>2. ' + (zh ? "MiBoxer 2.4 GHz 射频灯具分区" : "MiBoxer 2.4 GHz Paired RF Zones") + ' (' + gws.length + ')</span><span id="gcmQuickRfBtns" style="display:flex;gap:5px;"></span></div>' +
          '<div class="mlrs-gcm-grid" id="gcmRfZonesGrid"></div>' +
        '</div>' +
        '<div class="mlrs-gcm-sec">' +
          '<div class="mlrs-gcm-sec-t"><span>3. ' + (zh ? "跨品牌智能家居灯具 (WiZ / Tuya / Zigbee / Matter)" : "External Smart Home Lights (WiZ · Tuya · Zigbee · Matter · WLED)") + ' (' + extLights.length + ')</span></div>' +
          '<div class="mlrs-gcm-grid" id="gcmExtLightsGrid"></div>' +
        '</div>' +
      '</div>' +
      '<div class="mlrs-gcm-ftr">' +
        '<div id="gcmSummaryTxt" style="font-size:11.5px;font-weight:600;color:#334155;"></div>' +
        '<div style="display:flex;gap:7px;align-items:center;">' +
          (isEdit ? '<button type="button" id="gcmDeleteBtn" style="padding:6px 12px;border-radius:999px;border:1px solid rgba(239,68,68,0.45);background:rgba(254,226,226,0.7);color:#b91c1c;font-weight:700;font-size:12px;cursor:pointer;">' + (zh ? "删除分组" : "Delete") + '</button>' : '') +
          '<button type="button" id="gcmCancelBtn" style="padding:6px 13px;border-radius:999px;border:1px solid #cbd5e1;background:#fff;color:#334155;font-weight:600;font-size:12px;cursor:pointer;">' + (zh ? "取消" : "Cancel") + '</button>' +
          '<button type="button" id="gcmSaveBtn" style="padding:6px 16px;border-radius:999px;border:1px solid rgba(30, 64, 175,0.55);background:linear-gradient(135deg,#eff6ff 0%,#dbeafe 100%);color:#1e3a8a;font-weight:800;font-size:12px;cursor:pointer;">' + (zh ? "💾 保存至网关" : "💾 Save Group") + '</button>' +
        '</div>' +
      '</div>';

    (this.shadowRoot || this).appendChild(backdrop);

    const iconBar = modal.querySelector("#gcmIconBar");
    const renderIcons = () => {
      iconBar.innerHTML = "";
      icons.forEach((ic) => {
        const b = document.createElement("button");
        b.type = "button";
        b.textContent = ic;
        b.style.cssText = "width:30px;height:30px;border-radius:8px;cursor:pointer;font-size:15px;border:1px solid " + (curIcon === ic ? "#1d4ed8;background:#eff6ff;" : "#cbd5e1;background:#fff;");
        b.onclick = () => { curIcon = ic; renderIcons(); };
        iconBar.appendChild(b);
      });
    };
    renderIcons();

    const updateSummary = () => {
      const tempGrp = { id: grpId, name: "tmp", member_keys: Array.from(selected) };
      const flat = this._flattenNestedGroupKeys(tempGrp, allGroups);
      const subCnt = Array.from(selected).filter((k) => k.startsWith("group:")).length;
      const rfCnt = flat.filter((k) => !k.startsWith("entity:")).length;
      const extCnt = flat.filter((k) => k.startsWith("entity:")).length;
      const sumEl = modal.querySelector("#gcmSummaryTxt");
      sumEl.textContent = (zh ? "已解析唯一灯具: " : "Flattened unique lights: ") + flat.length +
        " (" + rfCnt + " MiBoxer 2.4G" + (extCnt ? (" + " + extCnt + (zh ? " 智能家居灯" : " Smart Home")) : "") +
        (subCnt ? (" · " + subCnt + (zh ? " 个子组" : " nested sub-group(s)")) : "") + ")";
    };

    const makeToggleRow = (key, labelHtml, badgeHtml, disabledReason) => {
      const row = document.createElement("div");
      row.className = "mlrs-gcm-item" + (selected.has(key) ? " checked" : "") + (disabledReason ? " disabled" : "");
      if (disabledReason) row.title = disabledReason;
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = selected.has(key);
      cb.disabled = Boolean(disabledReason);
      cb.style.pointerEvents = "none";
      const content = document.createElement("div");
      content.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:6px;flex:1;min-width:0;";
      content.innerHTML = '<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600;">' + labelHtml + '</span>' + badgeHtml;
      row.appendChild(cb);
      row.appendChild(content);
      if (!disabledReason) {
        row.onclick = () => {
          if (selected.has(key)) selected.delete(key); else selected.add(key);
          cb.checked = selected.has(key);
          row.classList.toggle("checked", selected.has(key));
          updateSummary();
        };
      }
      return row;
    };

    // 1. Populate Nested Sub-Groups
    const sgGrid = modal.querySelector("#gcmSubGroupsGrid");
    const otherGroups = allGroups.filter((g) => g && String(g.id || "") !== grpId);
    if (!otherGroups.length) {
      sgGrid.innerHTML = '<div style="font-size:11.5px;color:#475569;">' + (zh ? "暂无其他分组可嵌套" : "Create sub-groups (e.g. Downstairs, Upstairs) first to nest them.") + '</div>';
    } else {
      otherGroups.forEach((g) => {
        const cid = String(g.id || g.name);
        const key = "group:" + cid;
        const causesCycle = isEdit && this._groupDependsOn(g, grpId.toLowerCase(), allGroups);
        const leafCnt = this._flattenNestedGroupKeys(g, allGroups).length;
        const badge = '<span class="mlrs-vchip is-subgrp" style="padding:1px 6px;font-size:11.5px;">' + (causesCycle ? (zh ? "⊘ 循环引用" : "⊘ Cycle") : ("↳ " + leafCnt + (zh ? " 盏灯" : " lights"))) + '</span>';
        sgGrid.appendChild(makeToggleRow(key, esc((g.icon || "✨") + " " + g.name), badge, causesCycle ? (zh ? "无法嵌套：该分组已包含当前正在编辑的分组" : "Cannot nest: this group already includes the group being edited") : ""));
      });
    }

    // 2. Populate MiBoxer 2.4 GHz Zones
    const rfGrid = modal.querySelector("#gcmRfZonesGrid");
    const sortedGws = gws.slice().sort((a, b) => ((Number(a.device.device_id) - Number(b.device.device_id)) || (Number(a.device.group_id) - Number(b.device.group_id))));
    const renderRfRows = () => {
      rfGrid.innerHTML = "";
      sortedGws.forEach((g) => {
        const d = g.device || {};
        const rt = String(d.device_type || d.remote_type || "fut089").toLowerCase();
        const mk = rt + ":" + d.device_id + ":" + d.group_id;
        const hx = "0x" + Number(d.device_id || 0).toString(16).toUpperCase().padStart(4, "0");
        const badge = '<span class="mlrs-vchip" style="--v-rgb:6, 182, 212;padding:1px 6px;font-size:11.5px;">2.4G · ' + hx + ' Z' + d.group_id + '</span>';
        rfGrid.appendChild(makeToggleRow(mk, esc(d.alias || ("Zone " + d.group_id)), badge, ""));
      });
    };
    renderRfRows();

    const qBtns = modal.querySelector("#gcmQuickRfBtns");
    const btnAllRf = document.createElement("button");
    btnAllRf.type = "button";
    btnAllRf.textContent = zh ? "全选 2.4G" : "All 2.4G";
    btnAllRf.style.cssText = "border:1px solid #cbd5e1;background:#fff;border-radius:999px;padding:1px 8px;font-size:11.5px;font-weight:700;cursor:pointer;";
    btnAllRf.onclick = () => {
      sortedGws.forEach((g) => { const d = g.device; selected.add(String(d.device_type || "fut089").toLowerCase() + ":" + d.device_id + ":" + d.group_id); });
      renderRfRows(); updateSummary();
    };
    const btnClrRf = document.createElement("button");
    btnClrRf.type = "button";
    btnClrRf.textContent = zh ? "清空" : "Clear";
    btnClrRf.style.cssText = "border:1px solid #cbd5e1;background:#fff;border-radius:999px;padding:1px 8px;font-size:11.5px;font-weight:700;cursor:pointer;";
    btnClrRf.onclick = () => {
      sortedGws.forEach((g) => { const d = g.device; selected.delete(String(d.device_type || "fut089").toLowerCase() + ":" + d.device_id + ":" + d.group_id); });
      renderRfRows(); updateSummary();
    };
    qBtns.appendChild(btnAllRf);
    qBtns.appendChild(btnClrRf);

    // 3. Populate External HA Lights (WiZ / Tuya / Zigbee / WLED / Matter)
    const extGrid = modal.querySelector("#gcmExtLightsGrid");
    if (!extLights.length) {
      extGrid.innerHTML = '<div style="font-size:11.5px;color:#475569;">' + (zh ? "当前 Home Assistant 中未检测到其他品牌的 light.* 实体（添加 WiZ / Tuya / Zigbee 灯具后将自动彩色归类显示在此处）" : "No external non-MiBoxer light.* entities detected in Home Assistant yet — WiZ, Tuya, Hue/Zigbee, WLED & Matter lights appear here automatically with vendor badges.") + '</div>';
    } else {
      extLights.forEach((el) => {
        const badge = '<span class="mlrs-vchip" style="--v-rgb:' + esc(el.vendor_rgb || "99, 102, 241") + ';padding:1px 6px;font-size:11.5px;">' + esc(el.vendor || "HA") + '</span>';
        extGrid.appendChild(makeToggleRow(el.member_key, esc(el.name || el.entity_id), badge, ""));
      });
    }

    updateSummary();

    const close = () => backdrop.remove();
    modal.querySelector("#gcmCloseTopBtn").onclick = close;
    modal.querySelector("#gcmCancelBtn").onclick = close;
    backdrop.onclick = (e) => { if (e.target === backdrop) close(); };

    const persistGroups = async (nextList) => {
      if (!this._hubDash.studio_meta) this._hubDash.studio_meta = {};
      if (!this._hubDash.studio_meta._house_org) this._hubDash.studio_meta._house_org = {};
      this._hubDash.studio_meta._house_org.custom_groups = nextList;
      this._renderHubOverviewCards();
      await this._hass.callApi("POST", "milight_remote_studio/hub_dashboard", {
        op: "save_custom_groups",
        custom_groups: nextList
      });
      await this._loadHubOverviewData(false);
    };

    const delBtn = modal.querySelector("#gcmDeleteBtn");
    if (delBtn) {
      delBtn.onclick = async () => {
        const nextList = allGroups
          .filter((g) => g && String(g.id) !== grpId)
          .map((g) => Object.assign({}, g, {
            member_keys: (Array.isArray(g.member_keys) ? g.member_keys : []).filter((k) => String(k).toLowerCase() !== ("group:" + grpId.toLowerCase()))
          }));
        close();
        await persistGroups(nextList);
      };
    }

    modal.querySelector("#gcmSaveBtn").onclick = async () => {
      const nm = String(modal.querySelector("#gcmNameInput").value || "").trim();
      if (!nm) { modal.querySelector("#gcmNameInput").focus(); return; }
      const mks = Array.from(selected);
      if (!mks.length) return;
      const newObj = { id: grpId, name: nm, icon: curIcon, member_keys: mks };
      const idx = allGroups.findIndex((g) => g && String(g.id) === grpId);
      const nextList = allGroups.slice();
      if (idx >= 0) nextList[idx] = newObj; else nextList.push(newObj);
      close();
      await persistGroups(nextList);
    };
  }
  _getFilteredGateways() {
    const dash = this._hubDash || {};
    const gws = Array.isArray(dash.gateways) ? dash.gateways : [];
    const house = (dash.studio_meta && dash.studio_meta._house_org) || {};
    const profiles = house.zone_profiles || {};
    const af = this._ovAreaFilter || "all";
    if (af === "all") return gws;
    return gws.filter((g) => {
      const d = g.device || {};
      const prof = profiles[`${d.device_id}:${d.group_id}`] || {};
      return af === "unassigned" ? !prof.area_id : prof.area_id === af;
    });
  }

  _renderSvgPreviewForRemote(modObj, remObj, uidSuffix) {
    try {
      const C = window.MiBoxerCatalog;
      if (!C || !modObj || typeof C.renderModelSvg !== "function") return null;
      const effFacia = (remObj && remObj.facia && remObj.facia.enabled !== false) ? remObj.facia : null;
      const effTz = (remObj && remObj.touch_zones) || modObj.touchZones || null;
      const uid = "ovpeel_" + (uidSuffix || Math.random().toString(36).slice(2, 8));
      const isLumPrev = Boolean(remObj && remObj.luminousPreview);
      const LP = window.MlrsLayeredPeel;
      const finalFacia = (isLumPrev && effFacia && LP && LP.ensureLuminousFaciaForNight)
        ? LP.ensureLuminousFaciaForNight(effFacia)
        : effFacia;
      const out = C.renderModelSvg(modObj, {
        size: "thumb",
        activeZone: 1,
        uid: uid,
        facia: finalFacia,
        touchZones: finalFacia ? effTz : null,
        luminousPreview: isLumPrev
      });
      if (!out) return null;
      if (typeof out === "string") {
        const tpl = document.createElement("template");
        tpl.innerHTML = out.trim();
        return tpl.content.firstElementChild;
      }
      return out;
    } catch (e) {
      if (window.__MLRS_DEBUG_SVG) console.warn("[MLRS] Peel SVG preview error:", e);
    }
    return null;
  }

  _buildRichLightTile(opts) {
    const { title, addrText, aura, onToggle, onBri, onCctMireds, onHueSat, onModeFlip, onNight } = opts;
    const card = document.createElement("div");
    card.className = "ha-lt-card" + (aura.isOn ? " is-on" : "");
    if (aura.isOn) {
      const sAlpha = (0.10 + (aura.level / 100) * 0.16).toFixed(2);
      const gAlpha = (0.16 + (aura.level / 100) * 0.22).toFixed(2);
      card.style.backgroundImage = `radial-gradient(125% 115% at 0% 0%, rgba(${aura.rgb.r},${aura.rgb.g},${aura.rgb.b},${sAlpha}) 0%, rgba(${aura.rgb.r},${aura.rgb.g},${aura.rgb.b},0.03) 65%, transparent 100%)`;
      card.style.borderColor = `rgba(${aura.rgb.r},${aura.rgb.g},${aura.rgb.b},0.62)`;
      card.style.boxShadow = `0 5px 16px -6px rgba(${aura.rgb.r},${aura.rgb.g},${aura.rgb.b},${gAlpha})`;
    }

    const solidRgb = `rgb(${aura.rgb.r},${aura.rgb.g},${aura.rgb.b})`;
    const briGrad = aura.isOn
      ? `linear-gradient(90deg, rgba(${aura.rgb.r},${aura.rgb.g},${aura.rgb.b},0.28) 0%, ${solidRgb} ${aura.level}%, rgba(148,163,184,0.22) ${aura.level}%)`
      : `rgba(148,163,184,0.22)`;

    card.innerHTML = `
      <div class="ha-lt-hdr">
        <div class="ha-lt-title-wrap">
          <div class="ha-lt-title" title="${title}">${title}</div>
          <div class="ha-lt-meta-row">
            <span class="ha-swatch-pill">
              <span class="ha-swatch-sq" style="background:${aura.isOn ? solidRgb : "#94a3b8"};${aura.isOn ? `box-shadow:0 1px 2px rgba(15,23,42,0.08);` : ""}"></span>
              <span class="js-sw-name">${aura.swatchName}</span>
            </span>
            <span class="ha-telem-txt js-telem">${aura.telem}</span>
            <button type="button" class="ha-mode-tag ${aura.isRgb ? "rgb" : "cct"}">${this._ovText(aura.isRgb ? "modeRgb" : "modeCct")}</button>
          </div>
        </div>
        <div style="display:inline-flex;align-items:center;gap:5px;flex-shrink:0">
          <button type="button" class="mlrs-tune-btn js-tune-toggle" title="Color, Kelvin &amp; Presets">${this._lang === "zh" ? "调光 ▾" : "Tune ▾"}</button>
          <button type="button" class="ha-pwr-pill">${this._ovText(aura.isOn ? "on" : "off")}</button>
        </div>
      </div>

      <div class="ha-coin-body">
        <div class="ha-hue-coin" title="2D Hue (angle) + Saturation (center=0% white, rim=100% vivid RGB)">
          <span class="ha-coin-dot"></span>
        </div>
        <div class="ha-sliders-col">
          <div class="ha-sl-row">
            <span class="ha-sl-lbl">${this._ovText("bri")}</span>
            <input type="range" class="ha-track bri-track" min="0" max="100" value="${aura.isOn ? aura.level : 0}" style="background:${briGrad};" />
            <span class="ha-sl-val js-bri-val">${aura.isOn ? aura.level : 0}%</span>
          </div>
          <div class="ha-sl-row">
            <span class="ha-sl-lbl">${this._ovText("cct")}</span>
            <input type="range" class="ha-track cct-track" min="153" max="370" value="${aura.cct.mireds}" />
            <span class="ha-sl-val js-cct-val">${aura.cct.k}K</span>
          </div>
        </div>
      </div>

      <div class="ha-lt-foot">
        <div class="ha-micro-swatches">
          <button type="button" class="ha-sw-dot" data-mired="365" style="background:#ffb86c;" title="2700K Warm"></button>
          <button type="button" class="ha-sw-dot" data-mired="250" style="background:#fff4dc;" title="4200K Neutral"></button>
          <button type="button" class="ha-sw-dot" data-mired="155" style="background:#cceeff;" title="6500K Daylight"></button>
          <button type="button" class="ha-sw-dot" data-hs="28,92" style="background:#ff7b1c;" title="Sunset Amber"></button>
          <button type="button" class="ha-sw-dot" data-hs="192,88" style="background:#14b8e4;" title="Ocean Cyan"></button>
          <button type="button" class="ha-sw-dot" data-hs="276,84" style="background:#1e40af;" title="Lounge Violet"></button>
          <button type="button" class="ha-sw-dot" data-hs="142,82" style="background:#22c55e;" title="Emerald"></button>
          ${onNight ? `<button type="button" class="ha-night-chip">${this._ovText("night")}</button>` : ""}
        </div>
        <span class="ha-addr-tag" data-hex-badge="1" title="${addrText}">${addrText}</span>
      </div>
    `;

    card.querySelector(".ha-pwr-pill").onclick = onToggle;
    card.querySelector(".ha-mode-tag").onclick = onModeFlip;

    const briInput = card.querySelector(".bri-track");
    const briValEl = card.querySelector(".js-bri-val");
    briInput.oninput = (e) => { briValEl.textContent = `${e.target.value}%`; };
    briInput.onchange = (e) => onBri(Number(e.target.value));

    const cctInput = card.querySelector(".cct-track");
    const cctValEl = card.querySelector(".js-cct-val");
    cctInput.oninput = (e) => {
      const pct = (Number(e.target.value) - 153) / (370 - 153);
      const k = Math.round(6500 - pct * (6500 - 2700));
      cctValEl.textContent = `${k}K`;
    };
    cctInput.onchange = (e) => onCctMireds(Number(e.target.value));

    const coinEl = card.querySelector(".ha-hue-coin");
    const dotEl = card.querySelector(".ha-coin-dot");
    const telemEl = card.querySelector(".js-telem");
    const swNameEl = card.querySelector(".js-sw-name");
    this._bindHueCoin(
      coinEl,
      dotEl,
      aura.hsv.h,
      aura.isRgb ? aura.hsv.s : 0,
      (h, s) => {
        telemEl.textContent = s < 14 ? `${aura.level || 100}% · White` : `${aura.level || 100}% · H${h}° S${s}%`;
        swNameEl.textContent = this._describeHueName(h, s);
      },
      (h, s) => onHueSat(h, s)
    );

    card.querySelectorAll("[data-mired]").forEach((b) => {
      b.onclick = () => onCctMireds(Number(b.getAttribute("data-mired")));
    });
    card.querySelectorAll("[data-hs]").forEach((b) => {
      b.onclick = () => {
        const [h, s] = b.getAttribute("data-hs").split(",").map(Number);
        onHueSat(h, s);
      };
    });
    if (onNight) {
      const nb = card.querySelector(".ha-night-chip");
      if (nb) nb.onclick = onNight;
    }
    return card;
  }

  _scheduleOverviewRender(delayMs = 16) {
    if (this._ovRenderRaf) cancelAnimationFrame(this._ovRenderRaf);
    if (this._ovRenderTimer) clearTimeout(this._ovRenderTimer);
    if (delayMs <= 16 && typeof requestAnimationFrame === "function") {
      this._ovRenderRaf = requestAnimationFrame(() => {
        this._ovRenderRaf = null;
        this._renderHubOverviewCards();
      });
    } else {
      this._ovRenderTimer = setTimeout(() => {
        this._ovRenderTimer = null;
        this._renderHubOverviewCards();
      }, delayMs);
    }
  }

  _renderHubOverviewCards() {
    this._applyOverviewStaticLabels();
    const dash = this._hubDash || {};
    const gws = Array.isArray(dash.gateways) ? dash.gateways : [];
    const about = dash.about || {};
    const meta = dash.studio_meta || {};
      const metaUpper = {};
      Object.keys(meta).forEach((k) => { metaUpper[String(k).toUpperCase()] = meta[k]; });
    const house = meta._house_org || {};
    const areas = Array.isArray(house.areas) ? house.areas : [];
    const rawCustomGroups = Array.isArray(house.custom_groups) ? house.custom_groups.slice() : [];
    const cgNames = new Set(rawCustomGroups.map((g) => String((g && g.name) || "").trim().toLowerCase()));
    if (gws.length >= 2) {
      const outRe = /fence|garden|outdoor|patio|yard|deck|garage|balcony|gate|pool/i;
      const sortedGws = gws.slice().sort((a, b) => {
        const da = (a && a.device) || {}, db = (b && b.device) || {};
        return (Number(da.device_id || 0) - Number(db.device_id || 0)) || (Number(da.group_id || 0) - Number(db.group_id || 0));
      });
      const allMks = [], indoorMks = [];
      sortedGws.forEach((g) => {
        const d = (g && g.device) || {};
        const did = Number(d.device_id || 0), gid = Number(d.group_id || 0);
        const rt = String(d.device_type || d.remote_type || "fut089").toLowerCase();
        if (did > 0 && gid > 0) {
          const mk = rt + ":" + did + ":" + gid;
          allMks.push(mk);
          if (!outRe.test(String(d.alias || ""))) indoorMks.push(mk);
        }
      });
      if (allMks.length >= 2 && !cgNames.has("all lights")) {
        rawCustomGroups.unshift({ id: "sync_all_lights", name: "All Lights", icon: "✨", member_keys: allMks });
      }
      if (indoorMks.length >= 2 && !cgNames.has("indoor lights")) {
        rawCustomGroups.unshift({ id: "sync_indoor_lights", name: "Indoor Lights", icon: "🏠", member_keys: indoorMks });
      }
    }
    const customGroups = rawCustomGroups;
    const profiles = house.zone_profiles || {};
    const rawRemPool = [
        ...(Array.isArray(dash.hub_remotes) ? dash.hub_remotes : []),
        ...(Array.isArray(dash.remotes) ? dash.remotes : []),
        ...(Array.isArray(this._remotes) ? this._remotes : [])
      ];
      const seenHx = new Set();
      const realRemotes = rawRemPool
        .map((r, i) => (typeof this._normalizeRemoteRecord === "function" ? this._normalizeRemoteRecord(r, i) : r))
        .filter((r) => {
          if (!r || r.isSampleCatalog) return false;
          const hx = String(r.hex_id || r.hex || "").trim().toUpperCase();
          if (!/^0X[0-9A-F]{1,4}$/.test(hx) || hx.startsWith("0XS") || seenHx.has(hx)) return false;
          seenHx.add(hx);
          return true;
        });

    // 1. Compact Telemetry Strip in Unified Top Bar
    const telemEl = this.querySelector("#haHubTelemStrip");
    if (telemEl) {
      const onCount = gws.filter((g) => g.state && String(g.state.state || "").toUpperCase() === "ON").length;
      const mqttOk = about.mqtt && about.mqtt.connected;
      const dualActive = about.radio2 && (about.radio2.dual_active || about.radio2.detected);
      const ipTxt = about.ip_address || (dash.hub_url || "").replace(/^https?:\/\//, "") || "Hub";
      const verTxt = about.version ? `v${about.version.split("-")[0]}` : "";
      telemEl.innerHTML = `
        <span class="ha-stat-chip"><span class="ha-dot-ok"></span> ${this._ovText("hubChip", { ip: ipTxt, ver: verTxt })}</span>
        <span class="ha-stat-chip"><span class="${mqttOk !== false ? "ha-dot-ok" : "ha-dot-warn"}"></span> ${this._ovText(mqttOk !== false ? "mqttOk" : "mqttWait")}</span>
        <span class="ha-stat-chip">📡 ${this._ovText(dualActive ? "dualRf" : "singleRf")}</span>
        <span class="ha-stat-chip">💡 ${this._ovText("zonesOn", { on: onCount, total: gws.length })}</span>
      `;
    }

    // 2. Area Filter Pills (including dedicated `✨ Groups & Hybrid` lighting tab)
    const areaBar = this.querySelector("#haAreaFilterBar");
    if (areaBar) {
      const grpTabName = this._isZhLang()
        ? ("✨ 灯光组与混合组 (" + customGroups.length + ")")
        : ("✨ Groups & Hybrid (" + customGroups.length + ")");
      const pills = [
        { id: "all", name: (this._isZhLang() ? ("💡 单灯分区 (" + gws.length + ")") : ("💡 Zone Lights (" + gws.length + ")")), isGrpTab: false },
        { id: "__groups__", name: grpTabName, isGrpTab: true }
      ];
      areas.forEach((a) => {
        const cnt = gws.filter((g) => (profiles[`${g.device.device_id}:${g.device.group_id}`] || {}).area_id === a.id).length;
        const ic = String(a.id || "").includes("outdoor") ? "🌿" : "��";
        pills.push({ id: a.id, name: `${ic} ${this._translateAreaName(a.name, a.id)} (${cnt})`, isGrpTab: false });
      });
      areaBar.innerHTML = "";
      pills.forEach((p) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "ha-area-pill" + (p.isGrpTab ? " grp-tab-pill" : "") + ((this._ovAreaFilter || "all") === p.id ? " active" : "");
        b.textContent = p.name;
        b.onclick = () => { this._ovAreaFilter = p.id; this._renderHubOverviewCards(); };
        areaBar.appendChild(b);
      });
    }

    // 3. TOP SECTION: Individual Paired Bulb Zone Tiles (All 8 visible above the fold!)
    const lightGrid = this.querySelector("#haLightZonesGrid");
    if (lightGrid && lightGrid.parentElement) {
      lightGrid.parentElement.style.display = (this._ovAreaFilter === "__groups__") ? "none" : "";
    }
    if (lightGrid && this._ovAreaFilter !== "__groups__") {
      const visibleGws = this._getFilteredGateways();
      if (!visibleGws.length) {
        lightGrid.innerHTML = `<div style="padding:14px;color:var(--secondary-text-color);font-size:12px;">${this._ovText(gws.length ? "noZonesInArea" : "loadingLights")}</div>`;
      } else {
        lightGrid.innerHTML = "";
        visibleGws.forEach((gw) => {
          const d = gw.device || {};
          const st = gw.state || {};
          const aura = this._computeTileAura(st);
          const hx = "0x" + Number(d.device_id || 0).toString(16).toUpperCase().padStart(4, "0");
          const prof = profiles[`${d.device_id}:${d.group_id}`] || {};
          const areaObj = areas.find((a) => a.id === prof.area_id);
          const locArea = areaObj ? this._translateAreaName(areaObj.name, areaObj.id) : "";

          const tile = this._buildRichLightTile({
            title: d.alias || `${hx} Z${d.group_id}`,
            addrText: `${locArea ? locArea + " · " : ""}${hx} Z${d.group_id}`,
            aura,
            onToggle: () => this._sendSingleLightCmd(gw, { status: aura.isOn ? "OFF" : "ON" }),
            onBri: (v) => this._sendSingleLightCmd(gw, v > 0 ? { status: "ON", level: v } : { status: "OFF", level: 0 }),
            onCctMireds: (mireds) => this._sendSingleLightCmd(gw, { status: "ON", command: "set_white", color_temp: mireds }),
            onHueSat: (h, s) => {
              if (s < 14) {
                this._sendSingleLightCmd(gw, { status: "ON", command: "set_white", color_temp: aura.cct.mireds });
              } else {
                const rgb = this._hsvToRgb(h, s, 100);
                this._sendSingleLightCmd(gw, { status: "ON", color: rgb }, { h, s });
              }
            },
            onModeFlip: () => {
              if (aura.isRgb) {
                this._sendSingleLightCmd(gw, { status: "ON", command: "set_white", color_temp: aura.cct.mireds });
              } else {
                const h = aura.hsv.h || 30, s = Math.max(40, aura.hsv.s || 82);
                this._sendSingleLightCmd(gw, { status: "ON", color: this._hsvToRgb(h, s, 100) }, { h, s });
              }
            },
            onNight: () => this._sendSingleLightCmd(gw, { command: "night_mode" })
          });
          lightGrid.appendChild(tile);
        });
      }
    }

    // 4. BOTTOM SECTION: Hybrid & Nested Multi-Zone Groups (Pure 2.4G RF Cyan vs Smart Mixed Violet + Tinted Fixture SVGs)

  const MLRS_FIXTURE_SPECS = {
    downlight: {
      labelEn: "Downlight", labelPluralEn: "Downlights", labelZh: "筒灯",
      svg: '<svg viewBox="0 0 20 20" fill="none"><ellipse cx="10" cy="5.5" rx="6.8" ry="2.3" stroke="currentColor" stroke-width="1.6"/><path class="fx-fill" d="M4.2 6.3L2.2 16.5h15.6L15.8 6.3H4.2Z" fill="currentColor" fill-opacity="0.34"/><path d="M6.2 10.5l-1.3 5M10 10.2v5.5M13.8 10.5l1.3 5" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/></svg>'
    },
    lamp: {
      labelEn: "Lamp", labelPluralEn: "Lamps", labelZh: "台灯/落地灯",
      svg: '<svg viewBox="0 0 20 20" fill="none"><path class="fx-fill" d="M5.5 3.2h9l2.3 7.3H3.2L5.5 3.2Z" fill="currentColor" fill-opacity="0.38" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><path d="M10 10.5v6.2M6.5 16.8h7" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>'
    },
    spot: {
      labelEn: "Spot", labelPluralEn: "Spots", labelZh: "射灯",
      svg: '<svg viewBox="0 0 20 20" fill="none"><path d="M4 3.5h6M7 3.5v2.8" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><rect class="fx-fill" x="5.2" y="6" width="6.5" height="5.2" rx="1.6" transform="rotate(-22 5.2 6)" fill="currentColor" fill-opacity="0.38" stroke="currentColor" stroke-width="1.5"/><path d="M12.2 11.2l4.8 4.8M9.6 13.2l4.4 4.3" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/></svg>'
    },
    sconce: {
      labelEn: "Outdoor/Wall", labelPluralEn: "Outdoor/Wall", labelZh: "壁灯/庭院灯",
      svg: '<svg viewBox="0 0 20 20" fill="none"><path d="M4 3v14" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><path class="fx-fill" d="M7 6.5h6.5l1.5 3.5-1.5 3.5H7V6.5Z" fill="currentColor" fill-opacity="0.38" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><path d="M10.5 3.2l2-1.5M10.5 16.8l2 1.5" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/></svg>'
    },
    strip: {
      labelEn: "Strip", labelPluralEn: "Strips", labelZh: "灯带",
      svg: '<svg viewBox="0 0 20 20" fill="none"><path class="fx-fill" d="M2.5 12.5c3-5 6-5 9 0s5 5 6-1" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/><circle cx="5.5" cy="10.2" r="1.3" fill="currentColor"/><circle cx="10" cy="11.2" r="1.3" fill="currentColor"/><circle cx="14.5" cy="13.2" r="1.3" fill="currentColor"/></svg>'
    },
    bulb: {
      labelEn: "Bulb", labelPluralEn: "Bulbs", labelZh: "球泡灯",
      svg: '<svg viewBox="0 0 20 20" fill="none"><path class="fx-fill" d="M10 2.6a5.4 5.4 0 0 0-3.4 9.6c.6.5 1 1.2 1.1 2h4.6c.1-.8.5-1.5 1.1-2A5.4 5.4 0 0 0 10 2.6Z" fill="currentColor" fill-opacity="0.38" stroke="currentColor" stroke-width="1.5"/><path d="M8 16.5h4M8.6 18.3h2.8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>'
    }
  };

  function resolveMlrsFixtureKind(nameStr) {
    const s = String(nameStr || "").toLowerCase();
    if (/downlight|recess|ceiling|can/.test(s)) return "downlight";
    if (/spot|track|gimbal|beam|accent/.test(s)) return "spot";
    if (/strip|tape|cove|neon|wled|bar|ribbon/.test(s)) return "strip";
    if (/lamp|bedside|budha|buddha|table|desk|floor|shade/.test(s)) return "lamp";
    if (/fence|sconce|wall|outdoor|garden|patio|porch|yard|gate|bollard/.test(s)) return "sconce";
    return "bulb";
  }

  function buildTintedFixtureIconHtml(kind, rgbObj, isOn) {
    const spec = MLRS_FIXTURE_SPECS[kind] || MLRS_FIXTURE_SPECS.bulb;
    let strokeCol = "#94a3b8";
    let glowCss = "none";
    if (isOn && rgbObj) {
      const r = Math.max(0, Math.min(255, Math.round(rgbObj.r || 255)));
      const g = Math.max(0, Math.min(255, Math.round(rgbObj.g || 190)));
      const b = Math.max(0, Math.min(255, Math.round(rgbObj.b || 110)));
      // Deepen bright pastel/white strokes slightly so the tinted SVG pops crisply on light cards
      const dr = Math.round(r * 0.76), dg = Math.round(g * 0.72), db = Math.round(b * 0.76);
      strokeCol = "rgb(" + dr + "," + dg + "," + db + ")";
      glowCss = "drop-shadow(0 0 3.5px rgba(" + r + "," + g + "," + b + ",0.72))";
    }
    return '<span class="mlrs-fx-icon" style="color:' + strokeCol + ';filter:' + glowCss + ';">' + spec.svg + '</span>';
  }

    const grpHdrEl = this.querySelector("#haCustomGroupsHdr");
    if (grpHdrEl) grpHdrEl.textContent = this._isZhLang() ? "✨ 智能与多分区灯光组" : "✨ Smart & Multi-Zone Lighting Groups";
    const composeBtn = this.querySelector("#haComposeGroupBtn");
    const composeLbl = this.querySelector("#haComposeGroupLbl");
    if (composeLbl) composeLbl.textContent = this._isZhLang() ? "+ 新建混合 / 嵌套灯组" : "+ Compose Hybrid / Nested Group";
    if (composeBtn) composeBtn.onclick = (ev) => { if (ev) { ev.preventDefault(); ev.stopPropagation(); } this._openGroupComposerModal(null); };

    const extLights = Array.isArray(dash.external_lights) ? dash.external_lights : [];
    const grpSec = this.querySelector("#haCustomGroupsSection");
    const grpGrid = this.querySelector("#haCustomGroupsGrid");
    const activeAreaFilter = this._ovAreaFilter || "all";
    if (grpSec && grpGrid) {
      const showGroupsSec = (activeAreaFilter === "__groups__");
      grpSec.style.display = showGroupsSec ? "" : "none";
      grpSec.style.borderTop = (activeAreaFilter === "__groups__") ? "none" : "1px solid var(--divider-color,#e2e8f0)";
      grpGrid.innerHTML = "";

      if (showGroupsSec) {
        customGroups.forEach((cg) => {
          const rawDirectKeys = Array.isArray(cg.member_keys) ? cg.member_keys : [];
          const directSubGroups = rawDirectKeys
            .filter((k) => String(k || "").toLowerCase().startsWith("group:"))
            .map((k) => {
              const ref = String(k).slice(6).trim().toLowerCase();
              return customGroups.find((g) => g && (String(g.id || "").toLowerCase() === ref || String(g.name || "").trim().toLowerCase() === ref));
            })
            .filter(Boolean);

          const mKeys = this._flattenNestedGroupKeys(cg, customGroups);
          const resolved = mKeys.map((mk) => this._resolveMemberRecord(mk, gws, extLights)).filter(Boolean);
          if (!resolved.length) return;

          const hasExternalSmart = resolved.some((m) => m.kind !== "rf");
          const isPureRfGroup = !hasExternalSmart;

          const anyOn = resolved.every((m) => m.state && String(m.state.state).toUpperCase() === "ON");
          const onCnt = resolved.filter((m) => m.state && String(m.state.state).toUpperCase() === "ON").length;
          const avgBri = Math.round(resolved.reduce((acc, m) => acc + Number((m.state && m.state.level) ?? 75), 0) / resolved.length);

          const mAuras = resolved.map((m) => this._computeTileAura(m.state || {}));
          const firstAura = mAuras[0] || this._computeTileAura({});
          const allSameMode = mAuras.length > 0 && mAuras.every((a) => Boolean(a.isRgb) === Boolean(firstAura.isRgb));
          const allSynced = anyOn && allSameMode && mAuras.every((a) => {
            if (firstAura.isRgb) {
              const dh = Math.abs(((a.hsv && a.hsv.h) || 0) - ((firstAura.hsv && firstAura.hsv.h) || 0));
              return Math.min(dh, 360 - dh) <= 18 && Math.abs(((a.hsv && a.hsv.s) || 0) - ((firstAura.hsv && firstAura.hsv.s) || 0)) <= 22;
            }
            return Math.abs(((a.cct && a.cct.mireds) || 250) - ((firstAura.cct && firstAura.cct.mireds) || 250)) <= 35;
          });

          const refState = allSynced
            ? (resolved[0].state || {})
            : { state: anyOn ? "ON" : "OFF", color_mode: "color_temp", bulb_mode: "white", color_temp: 250, level: avgBri };
          const synthAura = this._computeTileAura(Object.assign({}, refState, { state: anyOn ? "ON" : "OFF", level: avgBri }));
          if (!allSynced) {
            synthAura.swatchName = anyOn
              ? (this._isZhLang() ? "混合颜色/色温" : "Mixed Colors")
              : (this._isZhLang() ? ("未全开 (" + onCnt + "/" + resolved.length + ")") : ("Not All On (" + onCnt + "/" + resolved.length + ")"));
            synthAura.telem = anyOn
              ? (avgBri + "% · " + (this._isZhLang() ? "点选统一全组" : "Unsynced"))
              : (onCnt + "/" + resolved.length + " ON");
          }

          const vendorCounts = {};
          resolved.forEach((m) => { vendorCounts[m.vendor] = (vendorCounts[m.vendor] || 0) + 1; });
          const vendorSummary = Object.keys(vendorCounts).map((v) => vendorCounts[v] + " " + v).join(" + ");

          const gCard = this._buildRichLightTile({
            title: ((cg.icon ? cg.icon : (isPureRfGroup ? "📡" : "🔀")) + " " + (cg.name || "Group")),
            addrText: vendorSummary,
            aura: synthAura,
            onToggle: () => this._sendGroupLightCmd(mKeys, { status: anyOn ? "OFF" : "ON" }),
            onBri: (v) => this._sendGroupLightCmd(mKeys, v > 0 ? { status: "ON", level: v } : { status: "OFF", level: 0 }),
            onCctMireds: (mireds) => this._sendGroupLightCmd(mKeys, { status: "ON", command: "set_white", color_temp: mireds }),
            onHueSat: (h, s) => {
              if (s < 14) {
                this._sendGroupLightCmd(mKeys, { status: "ON", command: "set_white", color_temp: synthAura.cct.mireds });
              } else {
                const rgb = this._hsvToRgb(h, s, 100);
                this._sendGroupLightCmd(mKeys, { status: "ON", color: rgb }, { h, s });
              }
            },
            onModeFlip: () => {
              if (synthAura.isRgb) {
                this._sendGroupLightCmd(mKeys, { status: "ON", command: "set_white", color_temp: synthAura.cct.mireds });
              } else {
                const h = synthAura.hsv.h || 30, s = 82;
                this._sendGroupLightCmd(mKeys, { status: "ON", color: this._hsvToRgb(h, s, 100) }, { h, s });
              }
            },
            onNight: () => this._sendGroupLightCmd(mKeys, { command: "night_mode" })
          });

          // Apply distinct Pure 2.4G RF (Cyan) vs Smart Mixed (Violet-Indigo) card styling & header badge
          gCard.classList.add(isPureRfGroup ? "mlrs-grp-pure-rf" : "mlrs-grp-mixed-smart");
          const titleEl = gCard.querySelector(".ha-lt-title");
          if (titleEl) {
            const kindBadge = document.createElement("span");
            kindBadge.className = "mlrs-gkind-badge " + (isPureRfGroup ? "pure-rf" : "mixed-smart");
            if (isPureRfGroup) {
              kindBadge.textContent = directSubGroups.length
                ? (this._isZhLang() ? "2.4G 嵌套组" : "2.4G Nested RF")
                : (this._isZhLang() ? "纯 2.4G 射频组" : "2.4G RF Group");
            } else {
              kindBadge.textContent = this._isZhLang() ? "跨品牌智能混合组" : "Smart Mixed Group";
            }
            titleEl.appendChild(kindBadge);
          }

          // Edit `✎` button right beside power pill
          const pwrBtn = gCard.querySelector(".ha-pwr-pill");
          if (pwrBtn && pwrBtn.parentNode) {
            const wrap = document.createElement("div");
            wrap.style.cssText = "display:inline-flex;align-items:center;gap:4px;";
            const editBtn = document.createElement("button");
            editBtn.type = "button";
            editBtn.className = "mlrs-gedit-btn";
            editBtn.textContent = "✎";
            editBtn.title = this._isZhLang() ? "编辑此分组 / 嵌套与跨品牌成员" : "Edit group members, nested sub-groups & external lights";
            editBtn.onclick = (ev) => { ev.stopPropagation(); this._openGroupComposerModal(cg); };
            pwrBtn.parentNode.insertBefore(wrap, pwrBtn);
            wrap.appendChild(editBtn);
            wrap.appendChild(pwrBtn);
          }

          // Row A: Color-Tinted Fixture Type & Count Summary Bar (e.g. [Downlight x3] [Lamp x3] [Spot x1]) + Nested Sub-Groups
          const fxCounts = {};
          const fxSampleRgb = {};
          const fxAnyOn = {};
          resolved.forEach((m, idx) => {
            const fk = resolveMlrsFixtureKind(m.name);
            fxCounts[fk] = (fxCounts[fk] || 0) + 1;
            const isMOn = m.state && String(m.state.state).toUpperCase() === "ON";
            if (isMOn) {
              fxAnyOn[fk] = true;
              if (!fxSampleRgb[fk]) fxSampleRgb[fk] = mAuras[idx].rgb;
            } else if (!fxSampleRgb[fk]) {
              fxSampleRgb[fk] = synthAura.rgb;
            }
          });

          const fxBar = document.createElement("div");
          fxBar.className = "mlrs-fx-summary";
          directSubGroups.forEach((sg) => {
            const sgChip = document.createElement("span");
            sgChip.className = "mlrs-vchip is-subgrp";
            const sgCnt = this._flattenNestedGroupKeys(sg, customGroups).length;
            sgChip.textContent = "↳ " + (sg.icon || "🏠") + " " + sg.name + " (" + sgCnt + ")";
            sgChip.title = (this._isZhLang() ? "点击编辑嵌套子分组：" : "Click to edit nested sub-group: ") + sg.name;
            sgChip.onclick = () => this._openGroupComposerModal(sg);
            fxBar.appendChild(sgChip);
          });
          Object.keys(fxCounts).forEach((fk) => {
            const cnt = fxCounts[fk];
            const spec = MLRS_FIXTURE_SPECS[fk] || MLRS_FIXTURE_SPECS.bulb;
            const lbl = this._isZhLang() ? spec.labelZh : (cnt > 1 ? spec.labelPluralEn : spec.labelEn);
            const fp = document.createElement("span");
            fp.className = "mlrs-fx-pill";
            fp.innerHTML = buildTintedFixtureIconHtml(fk, fxSampleRgb[fk], Boolean(fxAnyOn[fk])) +
              '<span>' + cnt + " " + lbl + '</span>';
            fxBar.appendChild(fp);
          });
          gCard.appendChild(fxBar);

          // Row B: ALL Group Member Lights (Zero truncation!) with Live Color-Tinted Fixture Icons
          const vStrip = document.createElement("div");
          vStrip.className = "mlrs-vstrip full-members";
          resolved.forEach((m, idx) => {
            const ma = mAuras[idx];
            const isMOn = m.state && String(m.state.state).toUpperCase() === "ON";
            const fk = resolveMlrsFixtureKind(m.name);
            const chip = document.createElement("span");
            chip.className = "mlrs-vchip member-full" + (isMOn ? "" : " is-off");
            chip.style.setProperty("--v-rgb", m.vendor_rgb || "6, 182, 212");
            chip.title = "[" + m.vendor + "] " + m.name + " · " + (isMOn ? (ma.swatchName + " " + ma.level + "%") : "OFF");

            let inner = buildTintedFixtureIconHtml(fk, ma.rgb, isMOn);
            // Only show per-chip vendor tag on Smart Mixed Groups so pure 2.4G groups stay clean and uncluttered
            if (!isPureRfGroup) {
              inner += '<span class="mlrs-vtag" style="color:rgb(' + (m.vendor_rgb || "6,182,212") + ');">' + m.vendor + '</span>';
            }
            const safeNm = String(m.name || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
            inner += '<span>' + safeNm + '</span>';
            chip.innerHTML = inner;
            vStrip.appendChild(chip);
          });
          gCard.appendChild(vStrip);
          grpGrid.appendChild(gCard);
        });
      }
    }

    // 5. Split Pure 2.4 GHz Lighting Remotes (Left Panel) vs Smart Home Remotes with Animated 3D Crystal Chips (Right Panel)
    
  // === Shared Kinetic 3D Crystal Micro-Badge Resolver (from twin3d.html) ===
  const MC_SVGS = {
    bulb: '<svg viewBox="0 0 24 24" fill="none"><g class="k-rays" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M12 1.4v2.2M4.2 4.5l1.5 1.5M19.8 4.5l-1.5 1.5M1.8 11.2h2.1M20.1 11.2h2.1"/></g><path d="M9.2 18h5.6M10 21h4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><path d="M12 4.2a6.2 6.2 0 0 0-3.8 11.1c.6.5.9 1.1.9 1.9h5.8c0-.8.3-1.4.9-1.9A6.2 6.2 0 0 0 12 4.2Z" fill="currentColor" fill-opacity="0.38" stroke="currentColor" stroke-width="1.75"/></svg>',
    fan: '<svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="9.5" stroke="currentColor" stroke-opacity="0.26" stroke-width="1.2"/><g class="k-fan-blades"><path d="M12 10.2c-1.5-4.3.7-7.1 3.5-6.5 2.1.5 2.1 3.4-.9 6.1Z" fill="currentColor" fill-opacity="0.52" stroke="currentColor" stroke-width="1.2"/><path d="M13.8 12c4.3-1.5 7.1.7 6.5 3.5-.5 2.1-3.4 2.1-6.1-.9Z" fill="currentColor" fill-opacity="0.52" stroke="currentColor" stroke-width="1.2"/><path d="M12 13.8c1.5 4.3-.7 7.1-3.5 6.5-2.1-.5-2.1-3.4.9-6.1Z" fill="currentColor" fill-opacity="0.52" stroke="currentColor" stroke-width="1.2"/><path d="M10.2 12c-4.3 1.5-7.1-.7-6.5-3.5.5-2.1 3.4-2.1 6.1.9Z" fill="currentColor" fill-opacity="0.52" stroke="currentColor" stroke-width="1.2"/></g><circle cx="12" cy="12" r="2.2" fill="currentColor"/></svg>',
    ac: '<svg viewBox="0 0 24 24" fill="none"><rect x="2.5" y="3.5" width="19" height="7.5" rx="2.2" fill="currentColor" fill-opacity="0.28" stroke="currentColor" stroke-width="1.6"/><path d="M5 8.8h14" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/><path class="k-cool-w1" d="M6.5 13.2c-.8 1.6.8 2.8 0 4.5M12 13.2c-.8 1.6.8 2.8 0 4.5M17.5 13.2c-.8 1.6.8 2.8 0 4.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
    heat: '<svg viewBox="0 0 24 24" fill="none"><path class="k-heat-w1" d="M7.5 8c-.8-1.5.8-2.6 0-4.2M12 8c-.8-1.5.8-2.6 0-4.2M16.5 8c-.8-1.5.8-2.6 0-4.2" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><rect x="3.5" y="9.5" width="17" height="10.5" rx="2" fill="currentColor" fill-opacity="0.32" stroke="currentColor" stroke-width="1.6"/><path d="M7.5 9.5v10.5M12 9.5v10.5M16.5 9.5v10.5" stroke="currentColor" stroke-width="1.3"/></svg>',
    curtain: '<svg viewBox="0 0 24 24" fill="none"><path d="M2.5 4.5h19" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><g class="k-curt-l"><path d="M4.2 4.8h6.2v14.8H4.2V4.8Z" fill="currentColor" fill-opacity="0.38" stroke="currentColor" stroke-width="1.4"/></g><g class="k-curt-r"><path d="M13.6 4.8h6.2v14.8h-6.2V4.8Z" fill="currentColor" fill-opacity="0.38" stroke="currentColor" stroke-width="1.4"/></g></svg>',
    blind: '<svg viewBox="0 0 24 24" fill="none"><rect x="3" y="3" width="18" height="2.8" rx="1" fill="currentColor" fill-opacity="0.45" stroke="currentColor" stroke-width="1.4"/><g class="k-blind-stack"><path d="M5 8.5h14M5 11.5h14M5 14.5h14" stroke="currentColor" stroke-width="1.65" stroke-linecap="round"/><rect x="4.6" y="17.2" width="14.8" height="1.8" rx="0.8" fill="currentColor"/></g></svg>',
    garage: '<svg viewBox="0 0 24 24" fill="none"><path d="M3 10L12 3.5 21 10v10.5H3V10Z" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/><rect x="6" y="11.2" width="12" height="8.8" fill="currentColor" fill-opacity="0.32" stroke="currentColor" stroke-width="1.4"/><path d="M6 14.2h12M6 17.2h12" stroke="currentColor" stroke-width="1.2"/></svg>',
    sprinkler: '<svg viewBox="0 0 24 24" fill="none"><path d="M9.5 20.5h5M12 13.5v7" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><rect x="9.5" y="12" width="5" height="2.6" rx="1" fill="currentColor"/><path class="k-heat-w1" d="M12 12C10 6.5 5.8 5.5 3.2 9.5M12 12c2-5.5 6.2-6.5 8.8-2.5M12 12V4.5" stroke="currentColor" stroke-width="1.65" stroke-linecap="round"/></svg>',
    mist: '<svg viewBox="0 0 24 24" fill="none"><path class="k-heat-w1" d="M9.5 8c-.8-1.5.8-2.6 0-4.2M14.5 8c-.8-1.5.8-2.6 0-4.2" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><path d="M12 8.8c-3.2 3.6-5.2 6-5.2 8.6a5.2 5.2 0 0 0 10.4 0c0-2.6-2-5-5.2-8.6Z" fill="currentColor" fill-opacity="0.36" stroke="currentColor" stroke-width="1.6"/></svg>',
    tv: '<svg viewBox="0 0 24 24" fill="none"><rect x="2.5" y="4" width="19" height="13" rx="2.2" fill="currentColor" fill-opacity="0.26" stroke="currentColor" stroke-width="1.65"/><path d="M8.5 20.2h7M12 17v3.2" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/><line class="k-eq-1" x1="9" y1="14.5" x2="9" y2="7.5" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><line class="k-eq-2" x1="12" y1="14.5" x2="12" y2="7.2" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><line class="k-eq-3" x1="15" y1="14.5" x2="15" y2="8" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
    lock: '<svg viewBox="0 0 24 24" fill="none"><rect x="5" y="10.8" width="14" height="10" rx="2.2" fill="currentColor" fill-opacity="0.34" stroke="currentColor" stroke-width="1.7"/><path d="M8.2 10.8V7.2a3.8 3.8 0 0 1 7.6 0v3.6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><circle cx="12" cy="15.8" r="1.5" fill="currentColor"/></svg>',
    shield: '<svg viewBox="0 0 24 24" fill="none"><path d="M12 2.6 4.5 6v5.8c0 5 3.2 8.9 7.5 10.2 4.3-1.3 7.5-5.2 7.5-10.2V6L12 2.6Z" fill="currentColor" fill-opacity="0.34" stroke="currentColor" stroke-width="1.7"/><path d="m9.2 12.2 2 2 3.8-4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    plug: '<svg viewBox="0 0 24 24" fill="none"><path d="M9 3.2v4.3M15 3.2v4.3" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><path d="M6.8 7.5h10.4v3.2a5.2 5.2 0 0 1-5.2 5.2v4.8M12 15.9a5.2 5.2 0 0 1-5.2-5.2V7.5Z" fill="currentColor" fill-opacity="0.34" stroke="currentColor" stroke-width="1.7"/></svg>',
    spark: '<svg viewBox="0 0 24 24" fill="none"><g class="k-rays"><path d="m12 2.8 2.4 6.2 6.2 2.4-6.2 2.4-2.4 6.2-2.4-6.2-6.2-2.4 6.2-2.4L12 2.8Z" fill="currentColor" fill-opacity="0.38" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></g></svg>'
  };

  function resolveMiniCrystalSpec(kindOrEnt, labelHint) {
    const raw = (String(kindOrEnt || "") + " " + String(labelHint || "")).toLowerCase();
    if (/curtain|drape/.test(raw)) return { svg: MC_SVGS.curtain, rgb: "99, 102, 241" };
    if (/garage|gate/.test(raw))   return { svg: MC_SVGS.garage,  rgb: "245, 158, 11" };
    if (/cover|blind|shade|shutter|window/.test(raw)) return { svg: MC_SVGS.blind, rgb: "124, 58, 237" };
    if (/fan|purifier|vent/.test(raw)) return { svg: MC_SVGS.fan, rgb: "13, 148, 136" };
    if (/heat|radiator|boiler|warm/.test(raw)) return { svg: MC_SVGS.heat, rgb: "234, 88, 12" };
    if (/climate|thermostat|ac\b|aircon|cool|hvac/.test(raw)) return { svg: MC_SVGS.ac, rgb: "2, 132, 199" };
    if (/humid|mist|dehumid/.test(raw)) return { svg: MC_SVGS.mist, rgb: "6, 182, 212" };
    if (/valve|sprinkler|irrig|tap|water/.test(raw)) return { svg: MC_SVGS.sprinkler, rgb: "16, 185, 129" };
    if (/lock|deadbolt/.test(raw)) return { svg: MC_SVGS.lock, rgb: "5, 150, 105" };
    if (/alarm|security|shield|siren/.test(raw)) return { svg: MC_SVGS.shield, rgb: "220, 38, 38" };
    if (/media|tv|television|speaker|sonos|audio|amp/.test(raw)) return { svg: MC_SVGS.tv, rgb: "217, 70, 239" };
    if (/scene|script|autom/.test(raw)) return { svg: MC_SVGS.spark, rgb: "168, 85, 247" };
    if (/light|bulb|lamp|strip|sconce|downlight|spot/.test(raw)) return { svg: MC_SVGS.bulb, rgb: "245, 158, 11" };
    return { svg: MC_SVGS.plug, rgb: "59, 130, 246" };
  }

  function extractRemoteCrystalBindings(rem, metaEntry, rulesList, emptyText, precomputedSummary) {
    const hx = String((rem && (rem.hex || rem.hex_id)) || "").toUpperCase();
    const sumEntry = precomputedSummary && (precomputedSummary[hx] || precomputedSummary[hx.replace(/^0X/, "0x")]);
    const items = [];
    const seen = new Set();

    const pushTarget = (key, name, kind, statusTxt, isActive, detail) => {
      const cleanName = String(name || key || "Device")
        .replace(/^\[(ASH|GSH|Virtual|HA|HB|Alexa)\]\s*/i, "")
        .replace(/^(light|fan|climate|cover|switch|lock|media_player|humidifier|valve|scene|script)\./i, "")
        .replace(/_/g, " ")
        .trim();
      const dedupeKey = String(key || cleanName).toLowerCase();
      if (!cleanName || seen.has(dedupeKey)) return;
      seen.add(dedupeKey);
      const spec = resolveMiniCrystalSpec(kind || key, cleanName);
      items.push({
        name: cleanName,
        status: statusTxt || "",
        active: isActive !== false,
        detail: detail || `${cleanName}${statusTxt ? " (" + statusTxt + ")" : ""}`,
        svg: spec.svg,
        rgb: spec.rgb
      });
    };

    if (sumEntry && Array.isArray(sumEntry.devices) && sumEntry.devices.length) {
      sumEntry.devices.forEach((dv) => {
        pushTarget(dv.id || dv.name, dv.name, dv.kind, dv.status, dv.active, `Z${dv.zone || 1} ${dv.name}${dv.status ? " · " + dv.status : ""}`);
      });
    } else {
      (Array.isArray(rulesList) ? rulesList : []).forEach((ru) => {
        if (!ru || ru.enabled === false) return;
        if (String(ru.remoteHex || ru.remote_hex || "").toUpperCase() !== hx) return;
        const spec = ru.ruleSpec || ru.smartBind || {};
        const hap = ru.hapTarget || spec.hapTarget || {};
        const ent = ru.entity_id || spec.entity_id || spec.targetKey || hap.key || hap.aid || "";
        const devName = spec.deviceName || hap.serviceName || hap.name || ru.deviceName || ent;
        const kind = spec.kind || hap.kind || hap.serviceType || (String(ent).includes(".") ? String(ent).split(".")[0] : "");
        pushTarget(ent || devName, devName, kind, "", true, devName);
      });
    }

    if (!items.length) {
      return `<div class="mc-strip"><span class="mc-chip mc-empty">${emptyText}</span></div>`;
    }
    const maxShow = 5;
    const shown = items.slice(0, maxShow);
    const rest = items.slice(maxShow);
    const chipsHtml = shown.map((it) => {
      const safeTitle = String(it.detail || it.name).replace(/"/g, "&quot;");
      const safeLbl = String(it.name).replace(/</g, "&lt;");
      const stHtml = it.status ? `<span class="mc-st">${String(it.status).replace(/</g, "&lt;")}</span>` : "";
      const offCls = it.active ? "" : " is-off";
      return `<span class="mc-chip${offCls}" style="--mc-rgb:${it.rgb}" title="${safeTitle}"><span class="mc-ico">${it.svg}</span><span class="mc-lbl">${safeLbl}</span>${stHtml}</span>`;
    }).join("");
    const moreHtml = rest.length
      ? `<span class="mc-chip mc-more" title="${rest.map((x) => String(x.detail || x.name).replace(/"/g, "&quot;")).join(" • ")}">+${rest.length}</span>`
      : "";
    return `<div class="mc-strip">${chipsHtml}${moreHtml}</div>`;
  }

    const zhUi = this._isZhLang();
    const lHdr = this.querySelector("#haLightingRemsHdr");
    if (lHdr) lHdr.textContent = zhUi ? "📡 已配对 2.4 GHZ 照明主控遥控" : "📡 PAIRED 2.4 GHZ LIGHTING REMOTES";
    const lWbLbl = this.querySelector("#haLightingWbLbl");
    if (lWbLbl) lWbLbl.textContent = zhUi ? "照明遥控工作台 →" : "Lighting Remote Setup →";
    const sWbLbl = this.querySelector("#haSmartHomeWbLbl");
    if (sWbLbl) sWbLbl.textContent = zhUi ? "智能家居遥控工作台 →" : "Smart Home Remote Setup →";

    const dockEl  = this.querySelector("#haOverviewRemotesDock");
    const lSecEl  = this.querySelector("#haLightingRemotesSection");
    const lDockEl = this.querySelector("#haLightingRemotesDock");
    const haRules = Array.isArray(this._haSmartRules) ? this._haSmartRules : [];
    const bridges = [...((dash.settings && Array.isArray(dash.settings.zone_bridges)) ? dash.settings.zone_bridges : []), ...((dash.settings && Array.isArray(dash.settings.remote_bridges)) ? dash.settings.remote_bridges : []), ...(Array.isArray(dash.remote_bridges) ? dash.remote_bridges : [])];
    const remAreaMap = house.remote_area_list || {};

    const lightingEntries = [];
    const smartEntries = [];
    this._hiddenUnmappedRemotes = [];

    realRemotes.forEach((r) => {
      const hx = String(r.hex || r.hex_id || "").toUpperCase().replace(/^0X/, "0x");
      const m = metaUpper[hx.toUpperCase()] || meta[hx] || {};
      const tierMeta = (meta._tier_stencils && meta._tier_stencils.ha && meta._tier_stencils.ha[hx.toUpperCase()]) || {};
      const effMeta = Object.assign({}, m, tierMeta);
      const hasLocalHaRulesForRem = haRules.some((ru) => ru && ru.enabled !== false && String(ru.remoteHex || "").toUpperCase() === hx.toUpperCase());
      if (window.MlrsLayeredPeel && window.MlrsLayeredPeel.isRemoteVisibleOnPlatform) {
        if (!window.MlrsLayeredPeel.isRemoteVisibleOnPlatform(r, effMeta, "homeassistant", { hasLocalHaRules: hasLocalHaRulesForRem })) {
          return; // Strictly hide Homebridge-exclusive Smart-Home remotes & stencils in HA
        }
      }
      const modName = r.visual_model || r.model || "FUT089";
      const effFacia = (r.facia && r.facia.enabled !== false) ? r.facia : ((m.facia && m.facia.enabled !== false) ? m.facia : null);
      const isStencil = String(modName).toUpperCase().startsWith("CUST_") || Boolean(effFacia || m.linked_hex_id);
      const isVirt = Boolean(r.is_virtual || m.is_virtual || hx.toUpperCase().startsWith("0X4B"));
      const devInt = parseInt(hx.slice(2), 16) || 0;
      const bTgt = bridges.find((b) => Number(b.source_device_id) === devInt && Number(b.target_device_id) !== devInt);
      const pairedZoneCnt = gws.filter((g) => g.device && Number(g.device.device_id) === devInt).length;
      const hasHaRules = haRules.some((ru) => ru && ru.enabled !== false && String(ru.remoteHex || "").toUpperCase() === hx.toUpperCase());

      const bindSumMap = dash.remote_bindings_summary || {};
      const rSum = bindSumMap[hx.toUpperCase()] || null;
      const isVirtCarrier = rSum ? Boolean(rSum.is_virtual_carrier) : (isVirt || hx.toUpperCase().startsWith("0X3DB") || Boolean(r.gestures && (r.gestures.double || r.gestures.triple)) || !(m.linked_hex_id || r.linked_hex_id));
      const isPureLighting = rSum ? Boolean(rSum.is_pure_lighting) : (!isStencil && !isVirtCarrier && !hasHaRules && (hx.toUpperCase() === "0X125C" || pairedZoneCnt > 0 || Boolean(bTgt)));
      const padMap = Object.assign({}, (m && m.facia && m.facia.pads) || {}, (r && r.facia && r.facia.pads) || {});
      const hasPadSmartBind = Object.values(padMap).some((p) => p && typeof p === "object" && ((p.smartBind && (p.smartBind.entity_id || p.smartBind.targetKey || p.smartBind.deviceName)) || p.hb_accessory || p.entity_id));
      const hasMappedDevices = Boolean(hasHaRules || hasPadSmartBind || (rSum && Number(rSum.total_devices || 0) > 0));
      const isActiveSmartOrStencil = Boolean(isStencil || hasMappedDevices);
      const item = { r, hx, m, modName, effFacia, isStencil, isVirt: isVirtCarrier, devInt, bTgt, pairedZoneCnt, isPureLighting, rSum, isActiveSmartOrStencil };
      if (isPureLighting) lightingEntries.push(item);
      else if (isActiveSmartOrStencil) smartEntries.push(item);
      else {
        this._hiddenUnmappedRemotes = this._hiddenUnmappedRemotes || [];
        this._hiddenUnmappedRemotes.push(item);
      }
    });

    const openRemInStudio = (targetHex) => {
      const normHx = String(targetHex || "").toUpperCase();
      if (normHx) this._selHex = normHx;
      window.__MLRS_INITIAL_REMOTE_HEX = normHx;
      this._switchHaWorkspace("studio");
      const applySel = () => {
        if (this._wbInstance && typeof this._wbInstance.selectRemote === "function" && normHx) {
          this._wbInstance.selectRemote(normHx, true);
          return true;
        }
        const host = this.querySelector("#haSmartWorkbenchHost");
        if (!host) return false;
        const btn = host.querySelector(`[data-wb-rem="${normHx}"], [data-remote-hex="${normHx}"]`);
        if (btn) { try { btn.click(); return true; } catch (_) {} }
        return false;
      };
      setTimeout(() => { if (!applySel()) setTimeout(applySel, 180); }, 60);
    };

    const lWbBtn = this.querySelector("#haLightingWbBtn");
    if (lWbBtn) lWbBtn.onclick = () => openRemInStudio(lightingEntries[0] ? lightingEntries[0].hx : (realRemotes[0] && realRemotes[0].hex));
    const sWbBtn = this.querySelector("#haSmartHomeWbBtn");
    if (sWbBtn) sWbBtn.onclick = () => openRemInStudio(smartEntries[0] ? smartEntries[0].hx : (realRemotes[0] && realRemotes[0].hex));

    if (window.MlrsLayeredPeel && window.MlrsLayeredPeel.installLayeredPeelCardCss) {
      window.MlrsLayeredPeel.installLayeredPeelCardCss(this);
    }

    // Index physical remotes & linked children so base X-ray resolves real bulbs / relay chains cleanly
    const remByHex = {};
    const stencilChildByBaseHex = {};
    realRemotes.forEach((rr) => {
      const rhx = String(rr.hex || rr.hex_id || "").toUpperCase();
      if (!rhx) return;
      remByHex[rhx] = rr;
      const rm = metaUpper[rhx] || meta[rr.hex] || {};
      const lhx = String(rm.linked_hex_id || rr.linked_hex_id || "").toUpperCase();
      if (lhx && lhx !== rhx) stencilChildByBaseHex[lhx] = rr;
    });

    const buildHaRemoteCard = (entry, uidSuffix) => {
      const { r, hx, m, modName, isVirt, bTgt, pairedZoneCnt, isPureLighting } = entry;
      const LP = window.MlrsLayeredPeel || (window.MiLightRemoteStudio || {});
      const Cat = window.MiBoxerCatalog;
      const spec = (LP && LP.resolveLayeredRemoteSpec)
        ? LP.resolveLayeredRemoteSpec(r, m, Cat)
        : { baseId: modName, baseMod: null, overlayMod: null, effFacia: entry.effFacia, effTz: r.touch_zones || m.touch_zones, hasDistinctStencil: entry.isStencil };

      const baseMod = spec.baseMod;
      const overMod = spec.overlayMod || baseMod;
      const baseId = spec.baseId || "FUT089";
      const effFacia = spec.effFacia;
      const effTz = spec.effTz;

      // Resolve linked underlying base remote (disallow stencil-on-stencil!)
      const rawLinkedHx = String(m.linked_hex_id || r.linked_hex_id || "").toUpperCase();
      const linkedBaseRem = (rawLinkedHx && rawLinkedHx !== hx.toUpperCase()) ? remByHex[rawLinkedHx] : null;
      const linkedBaseMeta = linkedBaseRem ? (metaUpper[rawLinkedHx] || {}) : null;
      const validPhysLink = (linkedBaseRem && LP.isRemoteAlreadyStencilOrVirtual && !LP.isRemoteAlreadyStencilOrVirtual(linkedBaseRem, linkedBaseMeta))
        ? linkedBaseRem
        : null;

      // Only treat as peelable stencil when there is a real distinct stencil layer (blocks bare factory-on-factory!)
      const isStencil = Boolean(spec.hasDistinctStencil);

      // Inspect underlying substrate: physical_direct | physical_relay | virtual
      const subDevInt = validPhysLink
        ? (parseInt(String(validPhysLink.hex || validPhysLink.hex_id || "0").replace(/^0x/i, ""), 16) || 0)
        : (parseInt(hx.slice(2), 16) || 0);
      const subRelay = bridges.find((b) => Number(b.source_device_id) === subDevInt && Number(b.target_device_id) !== subDevInt) || bTgt;
      const relayMasterInt = subRelay ? Number(subRelay.target_device_id) : 0;
      const effectiveBulbDevInt = relayMasterInt || subDevInt;
      const subBulbZones = gws.filter((g) => g.device && Number(g.device.device_id) === effectiveBulbDevInt);
      const isTgtVirt = !validPhysLink && (entry.rSum ? Boolean(entry.rSum.is_virtual_carrier) : (isVirt || !pairedZoneCnt && !subRelay && hx.toUpperCase() !== "0X125C"));

      const baseKind = isTgtVirt ? "base-virt" : (subRelay ? "base-relay" : "base-phys");
      const baseMiniTag = isTgtVirt ? (zhUi ? "虚拟底座" : "VIRT BASE") : (subRelay ? (zhUi ? "射频转发" : "RF RELAY") : (zhUi ? "实体底座" : "REAL RF"));

      let themeCls = "theme-phys";
      let roleTxt = this._ovText("rolePhys");
      let summaryTxt = this._ovText("sumSmart");

      if (!isStencil && (hx.toUpperCase() === "0X125C" || pairedZoneCnt > 0)) {
        themeCls = "theme-master";
        roleTxt = this._ovText("roleMaster", { n: pairedZoneCnt || 8 });
        summaryTxt = this._ovText("sumMaster");
      } else if (isStencil) {
        themeCls = isTgtVirt ? "theme-stencil-virt" : "theme-stencil-real";
        const tgtLabel = validPhysLink
          ? `${baseId} (${validPhysLink.hex || validPhysLink.hex_id})`
          : (subRelay ? `${baseId} → 0x${relayMasterInt.toString(16).toUpperCase().padStart(4, "0")}` : baseId);
        roleTxt = this._ovText(isTgtVirt ? "roleStencilVirt" : "roleStencilReal", { tgt: tgtLabel });
        summaryTxt = zhUi
          ? (isTgtVirt ? "点击遥控右上折角，查看底层虚拟 Mi-Light 载波面板" : "点击遥控右上折角，透视底层实体遥控与关联灯区")
          : (isTgtVirt ? "Click corner fold on remote to X-ray virtual 2.4 GHz base" : "Click corner fold on remote to X-ray physical RF base & zones");
      } else if (bTgt) {
        themeCls = "theme-master";
        const tgtHx = "0x" + Number(bTgt.target_device_id).toString(16).toUpperCase().padStart(4, "0");
        roleTxt = this._ovText("roleRelay", { tgt: tgtHx });
        summaryTxt = this._ovText("sumRelay");
      } else if (isVirt) {
        themeCls = "theme-stencil-virt";
        roleTxt = this._ovText("roleVirt");
      }

      // If this physical lighting remote has a Smart-Home stencil mounted on top of it, show cross-link badge
      const mountedChild = stencilChildByBaseHex[hx.toUpperCase()];
      const mountedBadgeHtml = (!isStencil && mountedChild)
        ? `<div style="margin-top:3px;font-size:11.5px;font-weight:700;color:#1e40af;background:rgba(30, 64, 175,0.12);border:1px solid rgba(30, 64, 175,0.35);padding:2px 6px;border-radius:6px;display:inline-flex;align-items:center;gap:4px;">🩹 ${zhUi ? "已挂载定制贴膜：" : "Mounted Stencil: "}${mountedChild.name || mountedChild.hex}</div>`
        : "";

      const dispName = r.name || m.alias || `${baseId} (${hx})`;
      const zCnt = r.num_zones || (baseMod && baseMod.zones) || 8;
      const zTxt = `${zCnt}Z`;
      const peelVal = isStencil && (this._remPeelMap && this._remPeelMap[hx] !== undefined) ? this._remPeelMap[hx] : 0;
      const peelGeom = (LP && LP.computeDogEarPeelStyle) ? LP.computeDogEarPeelStyle(peelVal) : { clipPath: `inset(0 0 ${peelVal}% 0)`, flapSizePx: 14, isPeeled: peelVal >= 45 };
      const bareThumbUrl = `/milight_remote_studio_static/thumbs/${String(baseId).toLowerCase()}.svg`;
      const emptyMsg = zhUi ? "点击工作台绑定 HA 智能实体" : "Click Workbench → to map HA entities";
      const buildLightingZoneStrip = (zList) => {
        if (!Array.isArray(zList) || !zList.length) return "";
        const sorted = zList.slice().sort((a, b) => Number((a.device && a.device.group_id) || 0) - Number((b.device && a.device && a.device.group_id ? b.device.group_id : (b.device && b.device.group_id) || 0)));
        const shown = sorted.slice(0, 5);
        const rest = sorted.slice(5);
        const bulbSvg = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7V17h8v-2.3A7 7 0 0 0 12 2z"/></svg>';
        const chips = shown.map((g) => {
          const gd = g.device || {};
          const st = g.state || {};
          const zid = Number(gd.group_id || 0);
          const nm = String(gd.alias || ("Zone " + zid)).replace(/</g, "&lt;");
          const isOn = String(st.status || st.state || "OFF").toUpperCase() === "ON";
          const bri = st.level !== undefined ? Number(st.level) : (st.brightness !== undefined ? Math.round((Number(st.brightness) / 255) * 100) : null);
          const stTxt = isOn ? (bri !== null ? `${bri}%` : (zhUi ? "开" : "ON")) : (zhUi ? "关" : "OFF");
          const rgb = isOn ? "245, 158, 11" : "100, 116, 139";
          return `<span class="mc-chip${isOn ? "" : " is-off"}" style="--mc-rgb:${rgb}" title="Z${zid} ${nm} (${stTxt})"><span class="mc-ico">${bulbSvg}</span><span class="mc-lbl">Z${zid} ${nm}</span><span class="mc-st">${stTxt}</span></span>`;
        }).join("");
        const more = rest.length
          ? `<span class="mc-chip mc-more" title="${rest.map((g) => "Z" + ((g.device && g.device.group_id) || "") + " " + String((g.device && g.device.alias) || "").replace(/"/g, "&quot;")).join(" • ")}">+${rest.length}</span>`
          : "";
        return `<div class="mc-strip">${chips}${more}</div>`;
      };
      const crystalStripHtml = !isPureLighting
        ? extractRemoteCrystalBindings(r, m, haRules, emptyMsg, dash.remote_bindings_summary)
        : buildLightingZoneStrip(subBulbZones);

      // Build Underlying Base X-Ray box shown when peeled >= 45%
      let xrayHtml = "";
      if (isStencil) {
        if (isTgtVirt) {
          xrayHtml = `
            <div class="mlrs-xray-box base-virt">
              <div style="font-weight:800;">⚡ ${zhUi ? `底层虚拟 ${baseId} 载波 (${hx})` : `Underlying Virtual ${baseId} Base (${hx})`}</div>
              <div style="opacity:0.92;">${zhUi ? "纯智能家居 / 3D 专用虚拟射频通道 — 底层未配对实体 Mi-Light 灯具（无底层贴膜）。" : "Dedicated Virtual 2.4 GHz RF carrier for Smart-Home / 3D — no physical Mi-Light bulbs paired underneath."}</div>
            </div>`;
        } else {
          const baseHexDisp = validPhysLink ? (validPhysLink.hex || validPhysLink.hex_id) : hx;
          const relayNote = subRelay
            ? ` → ${zhUi ? "射频转发至" : "RF Relay →"} 0x${relayMasterInt.toString(16).toUpperCase().padStart(4, "0")}`
            : "";
          const zonePills = subBulbZones.slice(0, 4).map((g) => {
            const gd = g.device || {};
            return `<span style="background:rgba(255,255,255,0.85);border:1px solid rgba(14,116,144,0.3);border-radius:5px;padding:1px 5px;font-weight:700;font-size:11.5px;">Z${gd.group_id}: ${gd.alias || ("Zone " + gd.group_id)}</span>`;
          }).join("");
          const moreCnt = subBulbZones.length > 4 ? `<span style="font-size:11.5px;font-weight:700;">+${subBulbZones.length - 4}</span>` : "";
          xrayHtml = `
            <div class="mlrs-xray-box ${baseKind}">
              <div style="font-weight:800;">📡 ${zhUi ? `底层实体 ${baseId} (${baseHexDisp})` : `Underlying Real ${baseId} (${baseHexDisp})`}${relayNote}</div>
              <div style="display:flex;flex-wrap:wrap;gap:3px;">${zonePills || `<span style="opacity:0.85;">${zhUi ? "原厂标准 Mi-Light 触控层" : "Factory Mi-Light 2.4 GHz hardware substrate"}</span>`}${moreCnt}</div>
            </div>`;
        }
      }

      const rAreaIds = remAreaMap[hx] || remAreaMap[hx.toUpperCase()] || [];
      const areaBadgesHtml = Array.isArray(rAreaIds)
        ? rAreaIds.map((aid) => {
            const ao = areas.find((a) => a.id === aid);
            return ao ? `<span class="ha-stat-chip" style="font-size:11.5px;padding:1px 6px;">${this._translateAreaName(ao.name, ao.id)}</span>` : "";
          }).join("")
        : "";

      const rCard = document.createElement("div");
      rCard.className = `ha-hub-rcard ${themeCls}${peelGeom.isPeeled ? " is-peeled-xray" : ""}`;
      rCard.setAttribute("data-dock-hex", hx.toUpperCase());
      rCard.innerHTML = `
        <div class="ha-rc-top">
          <span class="ha-rc-role">${roleTxt}</span>
          <div style="display:inline-flex;align-items:center;gap:5px;">
            ${isStencil ? `
              <span role="button" tabindex="0" class="mlrs-night-pill js-night-btn${(this._remNightMap && this._remNightMap[hx]) ? " is-night" : ""}" title="${zhUi ? "切换夜光贴膜暗室发光预览" : "Toggle Night View (glow-in-the-dark luminous stencil preview)"}">
                🌙 <span class="js-night-lbl">${zhUi ? "夜光" : "Night"}</span>
              </span>
            ` : ""}
            <span class="ha-stat-chip" data-hex-badge="1" style="padding:1px 6px;font-size:11.5px;">${hx}</span>
          </div>
        </div>
        <div class="ha-rc-body">
          ${isStencil ? `
            <div class="mlrs-stack-art-wrap${peelGeom.isPeeled ? " is-peeled" : ""}${(this._remNightMap && this._remNightMap[hx]) ? " is-night-glow" : ""}">
              <div class="mlrs-stack-backing ${baseKind}"></div>
              <div class="ha-rc-art">
                <div class="ha-rc-art-layer js-bare-layer">
                  <img src="${bareThumbUrl}" alt="${baseId}" onerror="this.style.display='none'" />
                </div>
                <div class="ha-rc-art-layer js-stencil-layer" style="-webkit-clip-path:${peelGeom.clipPath};clip-path:${peelGeom.clipPath};background:var(--secondary-background-color,#f8fafc);"></div>
                <div class="mlrs-dogear-flap js-dogear-flap" style="width:${peelGeom.flapSizePx}px;height:${peelGeom.flapSizePx}px;opacity:${peelVal >= 96 ? 0 : 1};"></div>
              </div>
              <button type="button" class="mlrs-dogear-btn js-dogear-btn" title="${zhUi ? "点击揭开 / 盖回贴膜" : "Click folded corner to peel back / restore stencil"}"></button>
              <span class="mlrs-base-tag-mini ${baseKind}">${baseMiniTag}</span>
            </div>
          ` : `
            <div class="ha-rc-art">
              <div class="ha-rc-art-layer js-bare-layer">
                <img src="${bareThumbUrl}" alt="${baseId}" onerror="this.style.display='none'" />
              </div>
            </div>
          `}
          <div class="ha-rc-info">
            <div class="ha-rc-name" title="${dispName}">${dispName}</div>
            <div class="ha-rc-spec">${baseId} · ${r.remote_type || r.type || "fut089"} · ${zTxt}</div>
            ${isStencil ? `<div class="mlrs-info-layer-stack"><div class="js-top-stencil-bindings">${crystalStripHtml}</div>${xrayHtml}</div>` : `<div class="js-top-stencil-bindings">${crystalStripHtml}</div>`}
            ${mountedBadgeHtml}
            ${areaBadgesHtml ? `<div class="ha-rc-badges">${areaBadgesHtml}</div>` : ""}
          </div>
        </div>
        <div class="ha-rc-foot">
          <span class="ha-rc-summary" title="${summaryTxt}">${summaryTxt}</span>
          <div style="display:inline-flex;gap:5px;flex-shrink:0;">
            <button type="button" class="ha-act-chip" data-open-studio="${hx}" style="padding:3px 9px !important;font-size:11.5px !important;">${isPureLighting ? (zhUi ? "💡 配置 →" : "💡 Configure →") : this._ovText("studioBtn")}</button>
          </div>
        </div>
      `;

      const bareLayer = rCard.querySelector(".js-bare-layer");
      const bareSvg = this._renderSvgPreviewForRemote(baseMod, { facia: null }, `bare_${uidSuffix}`);
      if (bareSvg && bareLayer) { bareLayer.innerHTML = ""; bareLayer.appendChild(bareSvg); }

      if (isStencil) {
        const stenLayer = rCard.querySelector(".js-stencil-layer");
        const flapEl = rCard.querySelector(".js-dogear-flap");
        const wrapEl = rCard.querySelector(".mlrs-stack-art-wrap");
        const dogBtn = rCard.querySelector(".js-dogear-btn");
        const nightBtn = rCard.querySelector(".js-night-btn");

        const renderStenSvg = () => {
          const nightOn = Boolean(this._remNightMap && this._remNightMap[hx]);
          const stenSvg = this._renderSvgPreviewForRemote(overMod || baseMod, { facia: effFacia, touch_zones: effTz, luminousPreview: nightOn }, `sten_${uidSuffix}_${nightOn ? "N" : "D"}`);
          if (stenSvg && stenLayer) { stenLayer.innerHTML = ""; stenLayer.appendChild(stenSvg); }
          if (wrapEl) wrapEl.classList.toggle("is-night-glow", nightOn);
          if (nightBtn) nightBtn.classList.toggle("is-night", nightOn);
        };
        renderStenSvg();

        const applyPeelVal = (val) => {
          const pv = Math.max(0, Math.min(100, Number(val) || 0));
          this._remPeelMap = this._remPeelMap || {};
          this._remPeelMap[hx] = pv;
          const g = (LP && LP.computeDogEarPeelStyle) ? LP.computeDogEarPeelStyle(pv) : { clipPath: `inset(0 0 ${pv}% 0)`, flapSizePx: 14, isPeeled: pv >= 45 };
          if (stenLayer) {
            stenLayer.style.webkitClipPath = g.clipPath;
            stenLayer.style.clipPath = g.clipPath;
          }
          if (flapEl) {
            flapEl.style.width = g.flapSizePx + "px";
            flapEl.style.height = g.flapSizePx + "px";
            flapEl.style.opacity = pv >= 96 ? "0" : "1";
          }
          rCard.classList.toggle("is-peeled-xray", g.isPeeled);
          if (wrapEl) wrapEl.classList.toggle("is-peeled", g.isPeeled);
        };

        const togglePeel = (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          const cur = (this._remPeelMap && this._remPeelMap[hx]) || 0;
          applyPeelVal(cur >= 45 ? 0 : 82);
        };
        if (dogBtn) dogBtn.addEventListener("click", togglePeel);
        if (nightBtn) {
          nightBtn.addEventListener("click", (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            this._remNightMap = this._remNightMap || {};
            this._remNightMap[hx] = !this._remNightMap[hx];
            if (this._remNightMap[hx] && this._remPeelMap && this._remPeelMap[hx] >= 45) {
              applyPeelVal(0);
            }
            renderStenSvg();
          });
        }
      }

      const stuBtn = rCard.querySelector("[data-open-studio]");
      if (stuBtn) {
        stuBtn.onclick = (ev) => { ev.stopPropagation(); openRemInStudio(hx); };
      }
      return rCard;
    };

    if (lSecEl && lDockEl) {
      if (lightingEntries.length) {
        lSecEl.style.display = "";
        lDockEl.innerHTML = "";
        lightingEntries.forEach((entry, i) => lDockEl.appendChild(buildHaRemoteCard(entry, "L" + i)));
      } else {
        lSecEl.style.display = "none";
      }
    }

    if (dockEl) {
      dockEl.innerHTML = "";
      if (!smartEntries.length) {
        dockEl.innerHTML = `<div style="padding:14px;color:var(--secondary-text-color);font-size:12px;">${this._ovText("syncingRemotes")}</div>`;
      } else {
        smartEntries.forEach((entry, i) => dockEl.appendChild(buildHaRemoteCard(entry, "S" + i)));
      }
    }
  }
  _normalizeRemoteRecord(r, idx = 0) {
    if (!r || typeof r !== "object") return null;
    let hx = String(r.hex || r.hex_id || r.id_hex || "").trim();
    if (!hx && r.device_id !== undefined && r.device_id !== null && r.device_id !== "") {
      const n = Number(r.device_id);
      if (!Number.isNaN(n) && n > 0) hx = "0x" + n.toString(16).toUpperCase().padStart(4, "0");
    }
    if (!hx) hx = "0x" + (0xF000 + idx).toString(16).toUpperCase();
    hx = hx.toUpperCase().startsWith("0X") ? ("0x" + hx.slice(2).toUpperCase()) : ("0x" + hx.toUpperCase());
    r.hex = hx;
    r.hex_id = r.hex_id || hx;
    r.model = String(r.visual_model || r.model || "FUT089");
    if (r.linked_hex_id !== undefined && r.linked_hex_id !== null && r.linked_hex_id !== "") {
      const lhx = String(r.linked_hex_id).trim();
      r.linked_hex_id = lhx.toUpperCase().startsWith("0X") ? ("0x" + lhx.slice(2).toUpperCase()) : lhx;
    }
    return r;
  }

  _stateBucket(hex, zone) {
    const k = `${String(hex || this._selHex).toUpperCase()}:${Number(zone ?? this._selZone)}`;
    if (!this._analogState[k]) this._analogState[k] = {};
    return this._analogState[k];
  }

  // Maps raw RF hue -> visual angle (0 deg = 12 o'clock, 90 deg = 3 o'clock, sweeping CW)
  _rfHueToVisualDeg(hex, rawHue) {
    const h = normDeg(rawHue);
    const cal = this._calibrations[String(hex || "").toUpperCase()];
    if (cal && typeof cal.hueTopRaw === "number") {
      const dir = cal.hueDir || 1;
      return normDeg((h - cal.hueTopRaw) * dir);
    }
    // Default catalog alignment: raw hue 0 sits at 235 deg (7:50 o'clock) sweeping CW
    return normDeg(248 - h);
  }

  // Maps visual angle on screen (0 deg = 12 o'clock CW) -> raw hue to send to Hub
  _visualDegToHubHue(hex, visDeg) {
    const cal = this._calibrations[String(hex || "").toUpperCase()];
    if (cal && typeof cal.hueTopRaw === "number") {
      const dir = cal.hueDir || 1;
      return Math.round(normDeg(cal.hueTopRaw + visDeg * dir));
    }
    return Math.round(normDeg(248 - visDeg));
  }

  // Maps raw RF slider value -> 0..100% visual position (0% = left / bottom, 100% = right / top)
  _rfSliderToPct(hex, act, rawVal) {
    const n = Number(rawVal);
    if (!Number.isFinite(n)) return null;
    const key = (act === "color_temp") ? "kelvin" : act;
    const cal = this._calibrations[String(hex || "").toUpperCase()];
    const sCal = cal && cal.sliders && cal.sliders[key];
    if (sCal && typeof sCal.min === "number" && typeof sCal.max === "number" && Math.abs(sCal.max - sCal.min) >= 5) {
      return Math.max(0, Math.min(100, Math.round(((n - sCal.min) / (sCal.max - sCal.min)) * 100)));
    }
    if (key === "saturation") {
      // Physical FUT089 / MiBoxer saturation strip: Left = 100 (Full Vivid Color), Right = 0 (Desaturated White)!
      return Math.max(0, Math.min(100, Math.round(100 - n)));
    }
    if (key === "kelvin") {
      if (n >= 140 && n <= 500) {
        return Math.max(0, Math.min(100, Math.round(((370 - n) / (370 - 153)) * 100)));
      }
      if (n > 1000) {
        return Math.max(0, Math.min(100, Math.round(((n - 2700) / (6500 - 2700)) * 100)));
      }
      return Math.max(0, Math.min(100, Math.round(n)));
    }
    if (key === "brightness") {
      const pctRaw = n > 100 ? (n / 255) * 100 : n;
      const floor = 24;
      if (pctRaw <= floor) return 0;
      return Math.max(0, Math.min(100, Math.round(((pctRaw - floor) / (100 - floor)) * 100)));
    }
    return Math.max(0, Math.min(100, Math.round(n)));
  }

  _handleWizardRfCapture(hx, act, rawVal) {
const w = this._calWizard;
if (!w || w.hex !== hx || rawVal === undefined || rawVal === null) return false;
const v = Number(rawVal);
if (!Number.isFinite(v)) return false;
const now = Date.now();
if (w.stepEnteredAt && (now - w.stepEnteredAt < 500)) return false;

if (w.step === 1 && act === "hue") {
  w.liveVal = Math.round(normDeg(v));
  w.hueTopRaw = normDeg(v);
  this._renderHaLinkBar();
    this._renderCalBanner();
  clearTimeout(w._settleTimer);
  w._settleTimer = setTimeout(() => {
    if (this._calWizard === w && w.step === 1) {
      w.step = 2;
      w.liveVal = null;
      w.stepEnteredAt = Date.now();
      this._renderCalBanner();
    }
  }, 450);
  return true;
}

if (w.step === 2 && act === "hue") {
  w.liveVal = Math.round(normDeg(v));
  w._candRight = normDeg(v);
  this._renderCalBanner();
  clearTimeout(w._settleTimer);
  w._settleTimer = setTimeout(() => {
    if (this._calWizard === w && w.step === 2 && w._candRight !== undefined) {
      const rightRaw = w._candRight;
      const cwDelta = normDeg(rightRaw - w.hueTopRaw);
      const ccwDelta = normDeg(w.hueTopRaw - rightRaw);
      const hueDir = Math.abs(cwDelta - 90) <= Math.abs(ccwDelta - 90) ? 1 : -1;
      const existing = this._calibrations[hx] || {};
      this._calibrations[hx] = Object.assign({}, existing, { hueTopRaw: w.hueTopRaw, hueDir });
      w.step = 3;
      w.liveVal = null;
      w.stepEnteredAt = Date.now();
      this._saveCalibration(hx);
      this._renderCalBanner();
    }
  }, 450);
  return true;
}

if (w.step === 3 && (act === "brightness" || act === "kelvin" || act === "color_temp" || act === "saturation")) {
  const sKey = (act === "color_temp") ? "kelvin" : act;
  w.sliderAct = sKey;
  w.sliderMinRaw = v;
  w.liveVal = `${sKey} = ${v}`;
  this._renderCalBanner();
  return true;
}

if (w.step === 4 && ((act === "color_temp" ? "kelvin" : act) === w.sliderAct)) {
  w.sliderMaxRaw = v;
  w.liveVal = `${w.sliderAct} = ${v}`;
  this._renderCalBanner();
  return true;
}

return false;
}

  async _saveCalibration(hx) {
    if (!this._hass) return;
    try {
      await this._hass.callApi("POST", "milight_remote_studio/calibration", {
        hex: hx,
        cal: this._calibrations[hx] || {}
      });
    } catch (_) {}
  }

  async _resetCalibration(hx) {
    delete this._calibrations[hx];
    this._calWizard = null;
    if (this._hass) {
      try { await this._hass.callApi("POST", "milight_remote_studio/calibration", { hex: hx, reset: true }); } catch (_) {}
    }
    this._renderCalBanner();
    this._refreshStudioView();
  }

  set panel(panel) {
    this._panel = panel;
    if (this._hass && !this._rendered) {
      this._init();
    }
  }

  set hass(hass) {
    const firstHass = !this._hass && Boolean(hass);
    this._hass = hass;
    if (!this._rendered && (this.isConnected || this._panel)) {
      this._init();
      return;
    }
    if (this._rendered && hass) {
      this._ensureWsSubscription();
      if (!this._entitiesPopulated) {
        this._populateEntities();
      }
      if (firstHass) {
        this._loadHubOverviewData(false);
        this._loadRemotes();
      }
    }
  }

  get hass() {
    return this._hass;
  }

  connectedCallback() {
    if (!this._rendered && (this._hass || this._panel)) {
      this._init();
    } else if (this._rendered) {
      this._ensureWsSubscription();
      if (this._hass && (!this._hubDash || !Array.isArray(this._hubDash.gateways) || !this._hubDash.gateways.length)) {
        this._loadHubOverviewData(false);
      }
      if (!this._ovPollTimer) {
        this._ovPollTimer = setInterval(() => {
          if (this.isConnected && this._haWorkspaceTab === "overview") {
            this._loadHubOverviewData(false);
          }
        }, 6500);
      }
    }
  }

  disconnectedCallback() {
    if (typeof this._wsUnsub === "function") {
      try { this._wsUnsub(); } catch (_) {}
    }
    this._wsUnsub = null;
    if (this._ovPollTimer) {
      clearInterval(this._ovPollTimer);
      this._ovPollTimer = null;
    }
    if (this._hubPollTimer) {
      clearInterval(this._hubPollTimer);
      this._hubPollTimer = null;
    }
    if (this._ovRenderRaf) {
      cancelAnimationFrame(this._ovRenderRaf);
      this._ovRenderRaf = null;
    }
    if (this._ovRenderTimer) {
      clearTimeout(this._ovRenderTimer);
      this._ovRenderTimer = null;
    }
  }

  _init() {
    this._rendered = true;
    this._render();
    this._initHubOverviewWorkspace();
  }

  _ensureWsSubscription() {
    if (this._wsUnsub || !this._hass || !this._hass.connection) return;
    this._wsUnsub = this._hass.connection.subscribeEvents((ev) => {
      const d = (ev && ev.data) || {};
      const hx = String(d.hex || "").toUpperCase();
      if (!hx) return;
      const z = Number(d.zone ?? 1);
      const act = String(d.action || d.base_action || "on");
      const key = `${hx}:${z}`;
      if (d.source !== "rf" && this._localSuppress[key] && (Date.now() - this._localSuppress[key] < 950)) return;
      if (d.source === "rf" && this._localSuppress[key] && (Date.now() - this._localSuppress[key] < 450)) return;

      if (d.source === "rf" && this._calWizard && this._calWizard.hex === hx) {
        this._handleWizardRfCapture(hx, act, d.value);
      }
      this._triggerVisualFeedback(hx, act, z, d.source || "rf", d.value);
        const dockCard = this.querySelector(`[data-dock-hex="${hx}"]`);
        if (dockCard) { dockCard.classList.add("rf-hot"); clearTimeout(dockCard._rfT); dockCard._rfT = setTimeout(() => dockCard.classList.remove("rf-hot"), 1400); }

      if (Array.isArray(this._remotes) && window.MiLightRemoteStudio && window.MiLightRemoteStudio.resolvePhysicalToCustomAction) {
        this._remotes.forEach((cRem) => {
          if (String(cRem.linked_hex_id || "").toUpperCase() === hx) {
            const cHex = String(cRem.hex || "").toUpperCase();
            const cal = this._calibrations[cHex] || this._calibrations[hx] || {};
            const conv = window.MiLightRemoteStudio.resolvePhysicalToCustomAction(act, d.value, z, cRem.touch_zones, cal);
            const effAct = conv.converted ? conv.action : act;
            let effVal = conv.converted ? conv.value : d.value;
            const cMod0 = this._resolveModel(cRem);
            const fPads0 = (cRem.facia && cRem.facia.pads) || (cMod0 && cMod0.facia && cMod0.facia.pads) || {};
            const padCfg0 = fPads0[effAct] || {};
            if (padCfg0.segmentMode === "slider" && effAct.startsWith("hue_seg_") && d.value !== undefined) {
              const tz0 = normTouchZones(cRem.touch_zones);
              const n0 = Math.max(2, Number(tz0.hue_ring.segments || 6));
              const span0 = 360 / n0;
              const visDeg0 = this._rfHueToVisualDeg(hx, d.value);
              const segIdx0 = Math.max(0, Number(effAct.split("_").pop()) - 1);
              const sDeg0 = Number(tz0.hue_ring.offset_deg || 0) + segIdx0 * span0;
              const frac0 = Math.max(0, Math.min(1, (((visDeg0 - sDeg0) % 360 + 360) % 360) / span0));
              const sMin0 = Number(padCfg0.sliderMin ?? 0), sMax0 = Number(padCfg0.sliderMax ?? 100);
              effVal = Math.round(sMin0 + frac0 * (sMax0 - sMin0));
            }
            this._triggerVisualFeedback(cHex, effAct, z, d.source || "rf", effVal);
            if (false && (d.source || "rf") === "rf" && window.MiLightRemoteStudio.dispatchTo3dTwin) {
              const cMod = this._resolveModel(cRem);
              const bMod = (window.MiBoxerCatalog && window.MiBoxerCatalog.resolveBaseModel) ? window.MiBoxerCatalog.resolveBaseModel(cMod) : cMod;
              const fPads = (cRem.facia && cRem.facia.pads) || (cMod && cMod.facia && cMod.facia.pads) || {};
              const pKey = fPads[effAct] ? effAct : (fPads[`btn_${effAct}`] ? `btn_${effAct}` : (effAct === "set_white" ? "center_w" : (effAct === "night_mode" ? "btn_60s" : effAct)));
              const padCfg = fPads[pKey] || {};
              let outVal = effVal;
              let gest = "single_tap";
              if (padCfg.segmentMode === "slider") {
                gest = "slider";
                const pct = this._rfSliderToPct(hx, act, d.value);
                if (pct !== null && !effAct.startsWith("hue_seg_")) {
                  const sMin = Number(padCfg.sliderMin ?? 0), sMax = Number(padCfg.sliderMax ?? 100);
                  outVal = Math.round(sMin + (pct / 100) * (sMax - sMin));
                } else if (effAct.startsWith("hue_seg_") && d.value !== undefined) {
                  const tz = normTouchZones(cRem.touch_zones);
                  const n = Math.max(2, Number(tz.hue_ring.segments || 6));
                  const span = 360 / n;
                  const visDeg = this._rfHueToVisualDeg(hx, d.value);
                  const segIdx = Math.max(0, Number(effAct.split("_").pop()) - 1);
                  const sDeg = Number(tz.hue_ring.offset_deg || 0) + segIdx * span;
                  const frac = Math.max(0, Math.min(1, (((visDeg - sDeg) % 360 + 360) % 360) / span));
                  const sMin = Number(padCfg.sliderMin ?? 0), sMax = Number(padCfg.sliderMax ?? 100);
                  outVal = Math.round(sMin + frac * (sMax - sMin));
                }
              }
              window.MiLightRemoteStudio.dispatchTo3dTwin(
                { id: cHex, name: cRem.name, hexId: cHex, facia: cRem.facia || (cMod && cMod.facia), touchZones: cRem.touch_zones, suggested_bindings: cRem.suggested_bindings || [] },
                bMod, pKey, outVal ?? 100, z, { gesture: gest, padKey: pKey }
              );
            }
          }
        });
      }
    }, "milight_remote_event");
  }

  async _mergeHubMetaIntoRemotes() {
    try {
      const hubUrl = this._getHubUrl();
      if (this._hass) {
        try {
          const metaRes = await this._hass.callApi("GET", "milight_remote_studio/studio_meta");
          if (metaRes && Array.isArray(metaRes.custom_models) && window.MiBoxerCatalog && window.MiBoxerCatalog.registerCustomModels) {
            window.MiBoxerCatalog.registerCustomModels(metaRes.custom_models);
          }
          if (metaRes && metaRes.studio_meta && typeof metaRes.studio_meta === "object" && Array.isArray(this._remotes)) {
            this._remotes.forEach((r) => {
              const hx = String(r.hex || "").toUpperCase();
              const m = metaRes.studio_meta[r.hex] || metaRes.studio_meta[hx] || metaRes.studio_meta[hx.replace(/^0X/, "0x")];
              if (m) {
                if (m.facia) r.facia = m.facia;
                if (m.linked_device_id !== undefined) r.linked_device_id = m.linked_device_id;
                if (m.linked_hex_id !== undefined) r.linked_hex_id = m.linked_hex_id;
              }
            });
          }
        } catch (_) {}
      }
      if (window.MiBoxerCatalog && window.MiBoxerCatalog.syncCustomModelsFromHub) {
        await window.MiBoxerCatalog.syncCustomModelsFromHub(hubUrl).catch(() => {});
      }
      const hr = await fetch(`${hubUrl}/api/remotes`, { cache: "no-store" }).catch(() => null);
      if (!hr) return;
      if (!hr.ok) return;
      const list = await hr.json();
      try {
        const urlParams = new URLSearchParams(window.location.search || "");
        const deepHex = urlParams.get("remote");
        if (deepHex && !this._deepLinkApplied) {
          this._deepLinkApplied = true;
          this._selHex = deepHex;
        }
      } catch (_) {}
      const byHex = new Map();
      (Array.isArray(list) ? list : []).forEach((item) => {
        const hx = String(item.hex_id || "").toUpperCase();
        if (hx) byHex.set(hx, item);
      });
      if (Array.isArray(this._remotes)) {
        this._remotes.forEach((r) => {
          const hx = String(r.hex || "").toUpperCase();
          const hubItem = byHex.get(hx);
          if (hubItem) {
            r.device_id = hubItem.device_id;
            r.visual_model = hubItem.visual_model || r.visual_model || r.model;
            r.remote_type = hubItem.remote_type || r.remote_type;
            r.facia = hubItem.facia || r.facia;
            r.touch_zones = hubItem.touch_zones || r.touch_zones;
            r.linked_device_id = hubItem.linked_device_id || 0;
            r.linked_hex_id = hubItem.linked_hex_id || "";
          }
        });
      }
    } catch (_) {}
  }

  _getHubUrl() {
    const c = (this._panel && this._panel.config) || this._panelConfig || {}; return String(c.hub_url || "http://milight-hub.local").replace(/\/+$/, "");
  }

  _isCompatPair(custRem, physRem) {
    if (!custRem || !physRem || !window.MiBoxerCatalog || !window.MiBoxerCatalog.areModelsPhysicallyCompatible) return false;
    return window.MiBoxerCatalog.areModelsPhysicallyCompatible(this._resolveModel(custRem), this._resolveModel(physRem));
  }

  _findLinkedPair(rem) {
    if (!rem || !Array.isArray(this._remotes)) return null;
    const curUp = String(rem.hex || "").toUpperCase();
    const isCust = (x) => String(x.visual_model || x.model || "").startsWith("CUST_") || String(x.name || "").includes("[Showcase]");
    if (isCust(rem)) {
      const lhx = String(rem.linked_hex_id || "").toUpperCase();
      if (!lhx) return null;
      const phys = this._remotes.find((p) => String(p.hex || "").toUpperCase() === lhx);
      return (phys && this._isCompatPair(rem, phys)) ? { custom: rem, physical: phys } : null;
    }
    const cust = this._remotes.find((c) => isCust(c) && String(c.linked_hex_id || "").toUpperCase() === curUp && this._isCompatPair(c, rem));
    return cust ? { custom: cust, physical: rem } : null;
  }

  _openHaStencilDesigner(rem) {
    if (!window.MiLightRemoteStudio || !window.MiLightRemoteStudio.openFaciaDesigner) return;
    const target = rem || (this._remotes || []).find((x) => String(x.hex || "").toUpperCase() === String(this._selHex || "").toUpperCase()) || {};
    const mod = this._resolveModel(target);
    const hubUrl = this._getHubUrl();
    window.MiLightRemoteStudio.openFaciaDesigner({
          platform: "ha",
          fetchSmartTargets: () => this._hass.callApi("GET", "milight_remote_studio/smart_targets").then(r => r.devices || []),
          foldExternalDevices: (body) => this._hass.callApi("POST", "milight_remote_studio/fold_external_devices", body),
          onTestSmartRule: (sel) => this._hass.callApi("POST", "milight_remote_studio/smart_rules", {
            op: "test",
            rule: { id: "test_live", entity_id: sel.entity_id, ruleSpec: sel }
          }),
          onSaveSmartRule: async (sel, ctx) => {
            await this._hass.callApi("POST", "milight_remote_studio/smart_rules", {
              op: "upsert",
              rule: {
                replaceSlot: true,
                enabled: true,
                remoteHex: ctx.hexId,
                zone: ctx.activeZone ?? 1,
                control: ctx.slotKey || "on",
                gesture: sel.gesture || "single",
                virtualOnly: Boolean(sel.virtualOnly),
                entity_id: sel.entity_id,
                name: ctx.hexId + ' Z' + (ctx.activeZone ?? 1) + ' [' + ctx.slotKey + '] -> ' + sel.deviceName + ' (' + sel.summary + ')',
                ruleSpec: sel
              }
            });
          }, initialWorkflow: (() => { const w = this._pendingStencilWorkflow || null; this._pendingStencilWorkflow = null; return w; })(),
      hubUrl,
      model: mod,
      hexId: target.hex || this._selHex,
      linkedHexId: target.linked_hex_id || '',
      remoteName: target.name || mod.name || this._selHex,
      facia: target.facia || (mod && mod.facia),
      touchZones: target.touch_zones || (mod && mod.touchZones),
      calibration: this._calibrations[String(target.hex || "").toUpperCase()],
      onTestAction: (act, val, z) => {
        const thx = target.hex || this._selHex;
        this._triggerVisualFeedback(thx, act, z, "ui", val);
        this._throttledSend(thx, z, act, val);
      },
      onSaveCustomModel: async () => { await this._loadRemotes(); this._refreshStudioView(); },
      onDeleteCustomModel: async () => { await this._loadRemotes(); this._refreshStudioView(); }
    });
  }


  _mountCompanionFaceplate(hostEl, partnerRem, primaryRem) {
    const C = window.MiBoxerCatalog;
    if (!hostEl || !C || !partnerRem) return;
    const pHex = String(partnerRem.hex || "").toUpperCase();
    const pMod = this._resolveModel(partnerRem);
    hostEl.innerHTML = C.renderModelSvg(pMod, { activeZone: this._selZone, uid: "compfp", facia: partnerRem.facia, touchZones: partnerRem.touch_zones });
    this._mountOverlays(hostEl, partnerRem, this._selZone);

    hostEl.querySelectorAll(".mbx-seg-hit").forEach((segEl) => {
      const segAct = segEl.getAttribute("data-seg-act") || "";
      if (!segAct) return;
      segEl.style.cursor = "pointer";
      segEl.onclick = (ev) => {
        ev.stopPropagation();
        const mSeg = segAct.match(/_(\d+)$/);
        const segIdx = mSeg ? Number(mSeg[1]) : 1;
        this._baseAct = segAct;
        this._triggerVisualFeedback(partnerRem.hex, segAct, this._selZone, "ui", segIdx);
        this._mirrorVirtualAcrossPair(partnerRem, segAct, segIdx, this._selZone);
        this._throttledSend(partnerRem.hex, this._selZone, segAct, segIdx);
        this._updateYaml();
      };
    });

    const svgEl = hostEl.querySelector("svg");
    const tz = normTouchZones(partnerRem.touch_zones);
    const zBit = this._selZone < 16 ? (1 << this._selZone) : 0x8000;
    if (svgEl && !(tz.hue_ring.enabled && ((tz.hue_ring.zone_mask ?? 0xFFFF) & zBit))) {
      const wg = this._wheelGeometry(svgEl);
      if (wg) {
        const ringHit = document.createElementNS(MBX_SVG_NS, "circle");
        ringHit.setAttribute("cx", wg.cx.toFixed(1));
        ringHit.setAttribute("cy", wg.cy.toFixed(1));
        ringHit.setAttribute("r", wg.rTrack.toFixed(1));
        ringHit.setAttribute("fill", "none");
        ringHit.setAttribute("stroke", "rgba(0,0,0,0.001)");
        ringHit.setAttribute("stroke-width", (wg.rOut - wg.rIn + 6).toFixed(1));
        ringHit.style.cursor = "crosshair";
        svgEl.appendChild(ringHit);
        ringHit.onclick = (ev) => {
          ev.stopPropagation();
          const pt = this._svgRootPoint(svgEl, ev.clientX, ev.clientY);
          const visDeg = normDeg((Math.atan2(pt.y - wg.cy, pt.x - wg.cx) * 180) / Math.PI + 90);
          const hubHue = this._visualDegToHubHue(pHex, visDeg);
          this._triggerVisualFeedback(partnerRem.hex, "hue", this._selZone, "ui", hubHue, visDeg);
          this._mirrorVirtualAcrossPair(partnerRem, "hue", hubHue, this._selZone);
          this._throttledSend(partnerRem.hex, this._selZone, "hue", hubHue);
        };
      }
    }

    hostEl.querySelectorAll(".mbx-hit").forEach((el) => {
      const act = el.getAttribute("data-act") || "";
      const zAttr = el.getAttribute("data-zone");
      if (act === "hue") return;
      el.onclick = (ev) => {
        ev.stopPropagation();
        if (zAttr !== null && zAttr !== "") {
          this._selZone = Number(zAttr);
          this._activeZones[pHex] = this._selZone;
          this._activeZones[String(primaryRem.hex || "").toUpperCase()] = this._selZone;
          if (act === "zone") { this._refreshStudioView(); return; }
        }
        let sendAct = act === "zone_on" ? "on" : (act === "zone_off" ? "off" : act);
        let sendVal = undefined;
        const _pKey = el.getAttribute("data-pad-key") || ""; const _tag = el.tagName.toLowerCase(); const _isDiscBtn = /^(btn_|center_|zone_|stk_)/i.test(_pKey) || _tag === "text" || _tag === "polygon" || Boolean(el.querySelector && el.querySelector("polygon")) || (_tag === "circle" && el.getAttribute("fill") !== "none" && parseFloat(el.getAttribute("r") || "0") < 25);
        if (ANALOG_ACTS.has(act) && !_isDiscBtn && svgEl) {
          const pt = this._svgRootPoint(svgEl, ev.clientX, ev.clientY);
          const bb = this._barBBox(el);
          if (bb) {
            const horiz = bb.width >= bb.height;
            const ratio = horiz ? (pt.x - bb.x) / bb.width : (bb.y + bb.height - pt.y) / bb.height;
            const pct = Math.round(Math.max(0, Math.min(1, ratio)) * 100);
            sendVal = (act === "kelvin" || act === "color_temp") ? Math.round(370 - (pct / 100) * 217) : (act === "saturation" ? Math.round(100 - pct) : pct);
            this._triggerVisualFeedback(partnerRem.hex, sendAct, this._selZone, "ui", sendVal, pct);
            this._mirrorVirtualAcrossPair(partnerRem, sendAct, sendVal, this._selZone);
            this._throttledSend(partnerRem.hex, this._selZone, sendAct, sendVal);
            return;
          }
        }
        this._triggerVisualFeedback(partnerRem.hex, sendAct, this._selZone, "ui");
        this._mirrorVirtualAcrossPair(partnerRem, sendAct, sendVal, this._selZone);
        this._throttledSend(partnerRem.hex, this._selZone, sendAct, sendVal);
      };
    });

    this._renderOverlayLabelsOnSvg(svgEl, pHex);
    this._renderAnalogIndicators(hostEl, pHex, this._selZone);
  }

  _mirrorVirtualAcrossPair(srcRem, act, val, zone) {
    if (!srcRem || !window.MiLightRemoteStudio) return;
    const pair = this._findLinkedPair(srcRem);
    if (!pair) return;
    const srcUp = String(srcRem.hex || "").toUpperCase();
    const custUp = String(pair.custom.hex || "").toUpperCase();
    const physUp = String(pair.physical.hex || "").toUpperCase();
    if (srcUp === custUp) {
      const cal = this._calibrations[physUp] || this._calibrations[custUp] || {};
      const rev = window.MiLightRemoteStudio.resolveCustomToPhysicalAction
        ? window.MiLightRemoteStudio.resolveCustomToPhysicalAction(act, val, zone, pair.custom.touch_zones, cal)
        : { action: act, value: val, converted: false };
      this._triggerVisualFeedback(pair.physical.hex, rev.action, zone, "ui", rev.value, rev.visDeg !== undefined ? rev.visDeg : rev.pct);
      if (this._liveSend && !/^(hue|cct|sat|bri)_seg_\d+$/.test(act)) {
        this._throttledSend(pair.physical.hex, zone, rev.action, rev.value);
      }
    } else if (srcUp === physUp) {
      const cal = this._calibrations[custUp] || this._calibrations[physUp] || {};
      const conv = window.MiLightRemoteStudio.resolvePhysicalToCustomAction
        ? window.MiLightRemoteStudio.resolvePhysicalToCustomAction(act, val ?? -1, zone, pair.custom.touch_zones, cal)
        : { action: act, value: val, converted: false };
      this._triggerVisualFeedback(pair.custom.hex, conv.converted ? conv.action : act, zone, "ui", conv.converted ? conv.value : val);
    }
  }

  _renderHaLinkBar() {
    const box = this.querySelector("#haLinkBar");
    if (!box || !Array.isArray(this._remotes) || !this._remotes.length) return;
    const selUp = String(this._selHex || "").toUpperCase();
    const cur = this._remotes.find((r) => String(r.hex || "").toUpperCase() === selUp) || this._remotes[0];
    if (!cur) { box.innerHTML = ""; return; }

    const curHexUp = String(cur.hex || "").toUpperCase();
    const vm = String(cur.visual_model || cur.model || "");
    const isCustom = vm.startsWith("CUST_") || String(cur.name || "").includes("[Showcase]");

    const isRemCustom = (r) => {
      const m = String(r.visual_model || r.model || "");
      return m.startsWith("CUST_") || String(r.name || "").includes("[Showcase]");
    };

    const saveLink = async (custRem, physRem, switchHex) => {
      const devId = Number(custRem.device_id || parseInt(String(custRem.hex || "0").replace(/^0x/i, ""), 16));
      const pId = physRem ? Number(physRem.device_id || parseInt(String(physRem.hex || "0").replace(/^0x/i, ""), 16)) : 0;
      const pHex = physRem ? String(physRem.hex || "") : "";
      const payload = { device_id: devId, hex_id: custRem.hex, linked_device_id: pId, linked_hex_id: pHex };
      let ok = false;
      if (this._hass) {
        try { await this._hass.callApi("POST", "milight_remote_studio/studio_meta", payload); ok = true; } catch (_) {}
      }
      if (!ok) {
        await fetch(`${this._getHubUrl()}/api/remotes/studio_meta`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
        }).catch(() => {});
      }
      custRem.linked_device_id = pId;
      custRem.linked_hex_id = pHex;
      if (pHex) this._pairViewMode = "split";
      await this._loadRemotes();
      if (switchHex) this._selHex = switchHex;
      this._refreshStudioView();
    };

    if (isCustom) {
      const reqShell = (window.MiBoxerCatalog && window.MiBoxerCatalog.resolveBaseHardwareId) ? window.MiBoxerCatalog.resolveBaseHardwareId(this._resolveModel(cur)) : "";
      const physList = this._remotes.filter((r) => !isRemCustom(r) && String(r.hex || "").toUpperCase() !== curHexUp && this._isCompatPair(cur, r));
      const curLinkHex = String(cur.linked_hex_id || "").toUpperCase();
      const linkedPhysObj = physList.find((p) => String(p.hex || "").toUpperCase() === curLinkHex);
      box.innerHTML = `
        <div style="padding:10px 12px;border-radius:10px;border:1px solid ${curLinkHex ? '#16a34a' : 'var(--divider-color)'};background:${curLinkHex ? 'rgba(22,163,74,0.09)' : 'var(--secondary-background-color)'};font-size:12px;text-align:left;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px;flex-wrap:wrap;">
            <span style="font-weight:700;">${curLinkHex ? `🟢 Linked to Live Panel: ${linkedPhysObj ? linkedPhysObj.name : curLinkHex} (${curLinkHex})` : '🔗 Link Custom Stencil to Configured Panel'}</span>
            <button id="haEditStencilBtn" class="sec" type="button" style="padding:3px 8px;font-size:11px;">🎨 Edit Stencil</button>
          </div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
            <select id="haPhysLinkSel" style="flex:1;min-width:155px;padding:5px 8px;font-size:12px;border-radius:6px;">
              <option value="">${physList.length ? `Unlinked (Virtual ${cur.hex} Only — Select ${reqShell} Hardware)` : `No ${reqShell} Hardware Registered (Virtual ${cur.hex} Only)`}</option>
              ${physList.map((p) => {
                const phx = String(p.hex || "").toUpperCase();
                return `<option value="${p.hex}" ${phx === curLinkHex ? 'selected' : ''}>${p.name || p.hex} (${p.hex} · ${p.visual_model || p.model || ''})</option>`;
              }).join("")}
            </select>
            ${curLinkHex ? `<button id="haJumpPhysBtn" class="sec" type="button" style="padding:5px 9px;font-size:11.5px;">View ${curLinkHex}</button>` : ""}
          </div>
        </div>`;
      const editBtn = box.querySelector("#haEditStencilBtn");
      if (editBtn) editBtn.onclick = () => this._openHaStencilDesigner(cur);
      const sel = box.querySelector("#haPhysLinkSel");
      if (sel) sel.onchange = () => {
        const target = sel.value ? this._remotes.find((x) => String(x.hex).toUpperCase() === String(sel.value).toUpperCase()) : null;
        saveLink(cur, target || null);
      };
      const jmp = box.querySelector("#haJumpPhysBtn");
      if (jmp) jmp.onclick = () => { this._selHex = curLinkHex; this._refreshStudioView(); };
    } else {
      const custList = this._remotes.filter((r) => isRemCustom(r) && this._isCompatPair(r, cur));
      const linkedHere = custList.filter((r) => String(r.linked_hex_id || "").toUpperCase() === curHexUp);
      if (linkedHere.length) {
        const cObj = linkedHere[0];
        box.innerHTML = `
          <div style="padding:10px 12px;border-radius:10px;border:1px solid #0369a1;background:rgba(2,132,199,0.09);font-size:12px;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;text-align:left;">
            <div>
              <div style="font-weight:700;">🔗 Linked Custom Stencil: ${cObj.name || cObj.hex}</div>
              <div style="font-size:11px;color:var(--secondary-text-color);">Physical presses on ${cur.hex} mirror live onto ${cObj.hex}.</div>
            </div>
            <div style="display:flex;gap:6px;">
              <button id="haOpenCustBtn" type="button" style="padding:5px 10px;font-size:11.5px;">Open Custom View &rarr;</button>
              <button id="haUnlinkCustBtn" class="sec" type="button" style="padding:5px 9px;font-size:11.5px;">Unlink</button>
            </div>
          </div>`;
        box.querySelector("#haOpenCustBtn").onclick = () => { this._selHex = cObj.hex; this._refreshStudioView(); };
        box.querySelector("#haUnlinkCustBtn").onclick = () => saveLink(cObj, null);
      } else if (custList.length) {
        box.innerHTML = `
          <div style="padding:10px 12px;border-radius:10px;border:1px solid var(--divider-color);background:var(--secondary-background-color);font-size:12px;text-align:left;">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
              <span style="font-weight:700;">🔗 Link a Custom Stencil to ${cur.name || cur.hex} (${cur.hex})</span>
              <button id="haNewStencilBtn" class="sec" type="button" style="padding:3px 8px;font-size:11px;">+ New Stencil</button>
            </div>
            <div style="display:flex;gap:6px;align-items:center;">
              <select id="haCustCompanionSel" style="flex:1;padding:5px 8px;font-size:12px;border-radius:6px;">
                ${custList.map((c) => `<option value="${c.hex}">${c.name || c.hex} (${c.visual_model || c.model || ''})</option>`).join("")}
              </select>
              <button id="haDoLinkCustBtn" type="button" style="padding:5px 10px;font-size:11.5px;white-space:nowrap;">Link &amp; Open</button>
            </div>
          </div>`;
        box.querySelector("#haNewStencilBtn").onclick = () => this._openHaStencilDesigner(cur);
        box.querySelector("#haDoLinkCustBtn").onclick = () => {
          const chosenHx = box.querySelector("#haCustCompanionSel").value;
          const chosenObj = this._remotes.find((x) => String(x.hex).toUpperCase() === String(chosenHx).toUpperCase());
          if (chosenObj) saveLink(chosenObj, cur, chosenObj.hex);
        };
      } else {
        box.innerHTML = "";
      }
    }
  }

  _resolveModel(r) {
    const C = window.MiBoxerCatalog;
    if (!C || !C.MODELS) return null;
    const vm = String((r && (r.visual_model || r.model)) || "").toUpperCase();
    const rt = String((r && (r.remote_type || r.type)) || "fut089").toLowerCase();
    return C.MODELS.find((m) => m.id.toUpperCase() === vm)
        || C.MODELS.find((m) => m.base && m.base.toUpperCase() === vm)
        || C.MODELS.find((m) => m.proto === rt)
        || C.MODELS[0];
  }
  _computedAction() {
    if (this._baseAct.includes("_seg_")) return this._baseAct;
    if (this._tapMod === "long") return (this._baseAct === "off") ? "night_mode" : "set_white";
    if (this._tapMod === "double") return `${this._baseAct}_double`;
    if (this._tapMod === "triple") return `${this._baseAct}_triple`;
    return this._baseAct;
  }

  _throttledSend(hex, zone, action, value) {
    if (!this._liveSend || !this._hass || !hex) return;
    const fire = (p) => {
      this._localSuppress[`${String(p.hex || "").toUpperCase()}:${p.zone}`] = Date.now();
      this._hass.callService("milight_remote_studio", "send_virtual_action", p);
    };
    const payload = { hex, zone, action };
    if (value !== undefined && value !== null) payload.value = value;
    const now = performance.now();
    const elapsed = now - this._sendThrottle.lastTs;
    if (elapsed >= 55) {
      this._sendThrottle.lastTs = now;
      clearTimeout(this._sendThrottle.timer);
      this._sendThrottle.pending = null;
      fire(payload);
    } else {
      this._sendThrottle.pending = payload;
      if (!this._sendThrottle.timer) {
        this._sendThrottle.timer = setTimeout(() => {
          this._sendThrottle.timer = null;
          this._sendThrottle.lastTs = performance.now();
          if (this._sendThrottle.pending) {
            const p = this._sendThrottle.pending;
            this._sendThrottle.pending = null;
            fire(p);
          }
        }, 55 - elapsed);
      }
    }
  }

  // Convert screen pointer into ROOT <svg> viewBox coordinates (immune to child rotate(145) transforms!)
  _svgRootPoint(svgEl, clientX, clientY) {
    const rect = svgEl.getBoundingClientRect();
    const vbRaw = (svgEl.getAttribute("viewBox") || "").trim().split(/[\s,]+/).map(Number);
    if (rect.width > 0 && rect.height > 0 && vbRaw.length === 4 && vbRaw[2] > 0 && vbRaw[3] > 0) {
      const vx = vbRaw[0], vy = vbRaw[1], vw = vbRaw[2], vh = vbRaw[3];
      const sc = Math.min(rect.width / vw, rect.height / vh);
      const rw = vw * sc, rh = vh * sc;
      const ox = rect.left + (rect.width - rw) / 2;
      const oy = rect.top + (rect.height - rh) / 2;
      return { x: vx + (clientX - ox) / sc, y: vy + (clientY - oy) / sc };
    }
    const pt = svgEl.createSVGPoint();
    pt.x = clientX;
    pt.y = clientY;
    const ctm = svgEl.getScreenCTM();
    return ctm ? pt.matrixTransform(ctm.inverse()) : { x: 0, y: 0 };
  }

  _wheelGeometry(svgEl) {
    const hueEl = svgEl.querySelector('circle.mbx-hit[data-act="hue"]') || svgEl.querySelector('.mbx-hit[data-act="hue"]');
    if (!hueEl) return null;
    if (hueEl.tagName.toLowerCase() === "circle" && hueEl.hasAttribute("r")) {
      const cx = parseFloat(hueEl.getAttribute("cx") || "0");
      const cy = parseFloat(hueEl.getAttribute("cy") || "0");
      const r = parseFloat(hueEl.getAttribute("r") || "0");
      const sw = parseFloat(hueEl.getAttribute("stroke-width") || "16");
      return { cx, cy, rTrack: r, rIn: Math.max(8, r - sw / 2), rOut: r + sw / 2 };
    }
    const bb = hueEl.getBBox();
    const r = Math.max(bb.width, bb.height) / 2;
    return { cx: bb.x + bb.width / 2, cy: bb.y + bb.height / 2, rTrack: r * 0.78, rIn: r * 0.54, rOut: r };
  }

  _findArcPath(barEl) {
    if (!barEl) return null;
    if (barEl.tagName && barEl.tagName.toLowerCase() === "path" && typeof barEl.getPointAtLength === "function") {
      return barEl;
    }
    const sub = barEl.querySelector ? barEl.querySelector("path") : null;
    if (sub && typeof sub.getPointAtLength === "function") return sub;
    return null;
  }

  _isSvgVisible(el) {
    if (!el || !el.isConnected) return false;
    if (typeof el.getClientRects === "function" && el.getClientRects().length === 0) return false;
    const svg = (el.tagName && el.tagName.toLowerCase() === "svg") ? el : (el.ownerSVGElement || (el.querySelector && el.querySelector("svg")));
    if (svg && (!svg.isConnected || (typeof svg.getClientRects === "function" && svg.getClientRects().length === 0))) return false;
    return true;
  }

  _watchVisibleSync(container) {
    if (!container || typeof ResizeObserver !== "function") return;
    if (!this._analogVisRo) {
      this._analogVisRo = new ResizeObserver((entries) => {
        if (!this._pendingAnalogSync) return;
        for (const en of entries) {
          if (en && en.contentRect && en.contentRect.width > 0 && en.contentRect.height > 0) {
            this._pendingAnalogSync = false;
            try { if (this._haWorkspaceTab === "studio" && typeof this._refreshStudioView === "function") this._refreshStudioView(); } catch (_) {}
            break;
          }
        }
      });
    }
    if (!this._analogVisObserved) this._analogVisObserved = new WeakSet();
    if (!this._analogVisObserved.has(container)) {
      this._analogVisObserved.add(container);
      try { this._analogVisRo.observe(container); } catch (_) {}
    }
  }

  _barBBox(barEl) {
    if (!barEl || !this._isSvgVisible(barEl)) return null;
    const candidates = [
      barEl.querySelector(":scope > rect"),
      barEl.querySelector(":scope > g > rect"),
      barEl
    ];
    for (const el of candidates) {
      if (!el || typeof el.getBBox !== "function") continue;
      let bb = null;
      try { bb = el.getBBox(); } catch (_) { continue; }
      if (bb && bb.width > 0.5 && bb.height > 0.5) return bb;
    }
    return null;
  }

  _renderAnalogIndicators(container, hex, zone, activePulseAct) {
    if (!container) return;
    const svgEl = container.querySelector("svg");
    if (!svgEl || !this._isSvgVisible(svgEl)) {
      this._pendingAnalogSync = true;
      this._watchVisibleSync(container);
      return;
    }
    let layer = svgEl.querySelector(".mbx-analog-pucks");
    if (!layer) {
      layer = document.createElementNS(MBX_SVG_NS, "g");
      layer.setAttribute("class", "mbx-analog-pucks");
      layer.style.pointerEvents = "none";
      svgEl.appendChild(layer);
    }
    layer.innerHTML = "";
    const hx = String(hex || this._selHex).toUpperCase();
    const st = this._stateBucket(hx, zone);

    // Draw Calibration Target Guide Crosshair on Main Faceplate when Wizard is active!
    if (this._calWizard && this._calWizard.hex === hx && container.id === "faceplateBox") {
      const wg = this._wheelGeometry(svgEl);
      if (wg && (this._calWizard.step === 1 || this._calWizard.step === 2)) {
        const targetDeg = this._calWizard.step === 1 ? 0 : 90;
        const tp = mbxPolar(wg.cx, wg.cy, wg.rTrack, targetDeg);
        const guide = document.createElementNS(MBX_SVG_NS, "circle");
        guide.setAttribute("cx", tp.x.toFixed(1));
        guide.setAttribute("cy", tp.y.toFixed(1));
        guide.setAttribute("r", "11");
        guide.setAttribute("fill", "rgba(56,189,248,0.28)");
        guide.setAttribute("stroke", "#0369a1");
        guide.setAttribute("stroke-width", "2.8");
        guide.setAttribute("stroke-dasharray", "3 2");
        layer.appendChild(guide);
      }
    }

    // 1. Exact Centerline Color Ring Puck
    if (st.hue && st.hue.visDeg !== undefined) {
      const wg = this._wheelGeometry(svgEl);
      if (wg && wg.rTrack > 0) {
        const pos = mbxPolar(wg.cx, wg.cy, wg.rTrack, st.hue.visDeg);
        const isRf = st.hue.src === "rf";
        const colorDeg = normDeg(240 - st.hue.visDeg);
        const glowCol = isRf ? "rgba(34,197,94,.95)" : "rgba(245,158,11,.95)";

        const halo = document.createElementNS(MBX_SVG_NS, "circle");
        halo.setAttribute("cx", pos.x.toFixed(1));
        halo.setAttribute("cy", pos.y.toFixed(1));
        halo.setAttribute("r", activePulseAct === "hue" ? "10.5" : "8.8");
        halo.setAttribute("fill", "none");
        halo.setAttribute("stroke", isRf ? "#4ade80" : "#fbbf24");
        halo.setAttribute("stroke-width", "3.2");
        halo.style.filter = `drop-shadow(0 0 6px ${glowCol})`;
        layer.appendChild(halo);

        const puck = document.createElementNS(MBX_SVG_NS, "circle");
        puck.setAttribute("cx", pos.x.toFixed(1));
        puck.setAttribute("cy", pos.y.toFixed(1));
        puck.setAttribute("r", "6.2");
        puck.setAttribute("fill", `hsl(${colorDeg}, 95%, 52%)`);
        puck.setAttribute("stroke", "#ffffff");
        puck.setAttribute("stroke-width", "2.2");
        layer.appendChild(puck);
      }
    }

    // 2. Slider Thumbs (with dualCctSatPillH fallback so saturation on FUT089 renders on the shared CCT/Sat bar!)
const hasDedicatedSat = Boolean(svgEl.querySelector('.mbx-hit[data-act="saturation"]'));
const sliderDefs = [
  { key: "brightness", sel: '.mbx-hit[data-act="brightness"], .mbx-hit[data-act="bri"], .mbx-hit[data-act="dim"]' },
  { key: "kelvin",     sel: '.mbx-hit[data-act="kelvin"], .mbx-hit[data-act="color_temp"], .mbx-hit[data-act="cct"]' },
  { key: "saturation", sel: hasDedicatedSat ? '.mbx-hit[data-act="saturation"], .mbx-hit[data-act="sat"]' : '.mbx-hit[data-act="kelvin"], .mbx-hit[data-act="color_temp"], .mbx-hit[data-act="cct"]' }
];
sliderDefs.forEach(({ key, sel }) => {
  const entry = st[key];
  if (!entry || entry.pct === undefined) return;
  if (!hasDedicatedSat && (key === "kelvin" || key === "saturation")) {
    const other = key === "kelvin" ? st.saturation : st.kelvin;
    if (other && (other.ts || 0) > (entry.ts || 0)) return;
  }
  const barEl = svgEl.querySelector(sel);
  if (!barEl) {
    if (window.__MLRS_DEBUG_SVG) {
      const acts = Array.from(svgEl.querySelectorAll("[data-act]")).map((n) => n.getAttribute("data-act"));
      console.debug("[MiLightStudio] No slider element for", key, "selector:", sel, "available data-act:", [...new Set(acts)]);
    }
    return;
  }
  const arcPath = this._findArcPath(barEl);
  const pct = Math.max(0, Math.min(100, Number(entry.pct))) / 100;
  let tx = null;
  let ty = null;

  if (arcPath && typeof arcPath.getTotalLength === "function" && arcPath.getTotalLength() > 0) {
    const pt = arcPath.getPointAtLength(pct * arcPath.getTotalLength());
    tx = pt.x;
    ty = pt.y;
  } else {
    const bb = this._barBBox(barEl);
    if (!bb) {
      if (window.__MLRS_DEBUG_SVG) console.debug("[MiLightStudio] Zero bbox for slider", key, barEl);
      return;
    }
    const horiz = bb.width >= bb.height;
    const pad = 2.5;
    tx = horiz ? (bb.x + pad + pct * Math.max(2, bb.width - pad * 2)) : (bb.x + bb.width / 2);
    ty = horiz ? (bb.y + bb.height / 2) : (bb.y + bb.height - pad - pct * Math.max(2, bb.height - pad * 2));
  }

  const isRf = entry.src === "rf";
  const fillCol = isRf ? "#86efac" : "#fde68a";
  const strokeCol = isRf ? "#15803d" : "#d97706";
  const glowCol = isRf ? "rgba(34,197,94,.95)" : "rgba(245,158,11,.95)";

  const thumb = document.createElementNS(MBX_SVG_NS, "rect");
  const tw = 7.5;
  const th = 14;
  thumb.setAttribute("x", (tx - tw / 2).toFixed(1));
  thumb.setAttribute("y", (ty - th / 2).toFixed(1));
  thumb.setAttribute("width", tw.toFixed(1));
  thumb.setAttribute("height", th.toFixed(1));
  thumb.setAttribute("rx", "3.5");
  thumb.setAttribute("fill", fillCol);
  thumb.setAttribute("stroke", strokeCol);
  thumb.setAttribute("stroke-width", "2.2");
  thumb.style.filter = `drop-shadow(0 0 6px ${glowCol})`;
  layer.appendChild(thumb);
});
}
  _pulseHits(container, act, zone, cls) {
    if (!container) return;
    const cleanAct = String(act || "").replace(/_(double|triple)$/, "");
    if (ANALOG_ACTS.has(cleanAct)) return;

    const targets = [];
    if (cleanAct.includes("_seg_")) {
      container.querySelectorAll(`.mbx-seg-hit[data-seg-act="${cleanAct}"]`).forEach((el) => targets.push(el));
    }
    if (cleanAct === "on" || cleanAct === "off" || cleanAct === "night_mode") {
      const zAct = (cleanAct === "on") ? "zone_on" : "zone_off";
      container.querySelectorAll(`.mbx-hit[data-act="${zAct}"][data-zone="${zone}"]`).forEach((el) => targets.push(el));
    }
    const mapped = ACT_TO_SVG[cleanAct] || [cleanAct];
    mapped.forEach((a) => {
      if (!ANALOG_ACTS.has(a)) {
        container.querySelectorAll(`.mbx-hit[data-act="${a}"]`).forEach((el) => targets.push(el));
      }
    });
    container.querySelectorAll(`.mbx-hit[data-act="zone"][data-zone="${zone}"]`).forEach((el) => targets.push(el));

    targets.forEach((el) => {
      el.classList.remove("fire-rf", "fire-ui");
      void el.offsetWidth;
      el.classList.add(cls);
      clearTimeout(el._pulseTimer);
      el._pulseTimer = setTimeout(() => el.classList.remove("fire-rf", "fire-ui"), 620);
    });
  }

  _canonAct(act) {
  const a = String(act || "").toLowerCase().replace(/^(set_|slider_)/, "");
  if (a === "color_temp" || a === "cct" || a === "temp") return "kelvin";
  if (a === "bri" || a === "dim" || a === "level") return "brightness";
  if (a === "sat") return "saturation";
  return a;
}

  _triggerVisualFeedback(hex, act, zone, source, rawVal, uiVisOverride) {
    const hx = String(hex || this._selHex).toUpperCase();
    const isRf = source === "rf";
    const cls = isRf ? "fire-rf" : "fire-ui";
    const z = Number(zone ?? 1);
    const cleanAct = this._canonAct(act);

    const prevHex = this._selHex.toUpperCase();
    const prevZone = this._selZone;
    const prevZoneForHex = this._activeZones[hx];
    this._activeZones[hx] = z;

    let needFullRebuild = false;
    if (isRf && this._remotes.some((r) => String(r.hex || "").toUpperCase() === hx)) {
      const curRem = this._remotes.find((r) => String(r.hex || "").toUpperCase() === prevHex);
      const curPair = this._findLinkedPair(curRem);
      const isPartnerInSplit = curPair && (String(curPair.custom.hex).toUpperCase() === hx || String(curPair.physical.hex).toUpperCase() === hx);
      if (prevHex === hx && prevZone !== z) {
        this._selZone = z;
        needFullRebuild = true;
      } else if (isPartnerInSplit && prevZone !== z) {
        this._selZone = z;
        needFullRebuild = true;
      }
    } else if (this._selHex.toUpperCase() === hx && prevZone !== z && ANALOG_ACTS.has(cleanAct)) {
      this._selZone = z;
      needFullRebuild = true;
    } else if (prevZoneForHex !== z) {
      needFullRebuild = true;
    }

    const bucket = this._stateBucket(hx, z);
    let dispVal = "";
    if (cleanAct === "hue") {
      const visDeg = (uiVisOverride !== undefined)
        ? normDeg(uiVisOverride)
        : (rawVal !== undefined && rawVal !== null ? this._rfHueToVisualDeg(hx, rawVal) : null);
      if (visDeg !== null) {
        bucket.hue = { visDeg, src: isRf ? "rf" : "ui", ts: Date.now() };
        dispVal = ` (${Math.round(visDeg)}° clock / raw ${rawVal ?? "--"})`;
      }
    } else if (ANALOG_ACTS.has(cleanAct)) {
      const pct = (uiVisOverride !== undefined)
        ? Math.round(uiVisOverride)
        : this._rfSliderToPct(hx, act, rawVal);
      if (pct !== null) {
        bucket[cleanAct] = { pct, src: isRf ? "rf" : "ui", ts: Date.now() };
        dispVal = ` (${pct}%)`;
      }
    }

    this._lastTelemetry[hx] = {
      source: isRf ? "rf" : "ui",
      text: `${isRf ? "RF" : "UI"} -> Z${z}: ${act}${dispVal}`
    };

    if (needFullRebuild) {
      this._refreshStudioView();
    } else {
      const cardEl = this.querySelector(`.rem-card[data-hex-up="${hx}"]`);
      if (cardEl) {
        const foot = cardEl.querySelector(".telem-foot");
        if (foot) foot.textContent = this._lastTelemetry[hx].text;
        const slot = cardEl.querySelector(".pill-slot");
        if (slot) slot.innerHTML = `<span class="src-pill ${isRf ? "rf" : "ui"}">${isRf ? "🟢 RF" : "🟠 UI"}</span>`;
      }
      const _selRemP = this._remotes.find((r) => String(r.hex || "").toUpperCase() === this._selHex.toUpperCase()); const _pairP = this._findLinkedPair(_selRemP); if (this._selHex.toUpperCase() === hx || (_pairP && String(_pairP.physical.hex).toUpperCase() === hx)) {
        const fpPill = this.querySelector("#fpSrcPill");
        if (fpPill) {
          fpPill.className = `src-pill ${isRf ? "rf" : "ui"}`;
          fpPill.textContent = isRf ? "🟢 Physical RF" : "🟠 Virtual UI";
        }
        const _earlyFp = this.querySelector("#faceplateBox"); if (_earlyFp) { _earlyFp.querySelectorAll("svg").forEach((s) => { s.removeAttribute("width"); s.removeAttribute("height"); }); }
    const badge = this.querySelector("#selSummary");
        if (isRf && !ANALOG_ACTS.has(cleanAct)) { this._baseAct = cleanAct; this._updateYaml(); } else if (badge) { badge.textContent = `${this._selHex} · Zone ${this._selZone} · ${this._computedAction()}`; }
      }
    }

    const cardBox = this.querySelector(`.rem-card[data-hex-up="${hx}"] .rem-thumb`) || this.querySelector(`.rem-card[data-hex-up="${hx.toLowerCase()}"] .rem-thumb`);
    this._renderAnalogIndicators(cardBox, hx, z, cleanAct);
    this._pulseHits(cardBox, act, z, cls);

    const fpBox = this.querySelector("#faceplateBox");
    const bareBox = this.querySelector("#haBareLayer");
    const overBox = this.querySelector("#haStencilLayer");
    const selRemNow = this._remotes.find((r) => String(r.hex || "").toUpperCase() === this._selHex.toUpperCase());
    const pairNow = this._findLinkedPair(selRemNow);
    if (pairNow && bareBox && overBox) {
      if (String(pairNow.physical.hex).toUpperCase() === hx) {
        this._renderAnalogIndicators(bareBox, hx, z, cleanAct);
        this._pulseHits(bareBox, act, z, cls);
        this._renderAnalogIndicators(overBox, hx, z, cleanAct);
        if (window.MiLightRemoteStudio && window.MiLightRemoteStudio.resolvePhysicalToCustomAction) {
          const tz = pairNow.custom.touch_zones || (this._resolveModel(pairNow.custom) || {}).touchZones;
          const cal = pairNow.custom.calibration || (this._resolveModel(pairNow.custom) || {}).calibration;
          const conv = window.MiLightRemoteStudio.resolvePhysicalToCustomAction(act, rawVal, z, tz, cal);
          const cAct = (conv && conv.converted) ? conv.action : act;
          this._pulseHits(overBox, cAct, z, cls);
        }
      }
      if (String(pairNow.custom.hex).toUpperCase() === hx) {
        this._renderAnalogIndicators(overBox, hx, z, cleanAct);
        this._pulseHits(overBox, act, z, cls);
      }
    } else if (fpBox && (this._selHex.toUpperCase() === hx || (pairNow && String(pairNow.physical.hex).toUpperCase() === hx))) {
      this._renderAnalogIndicators(fpBox, hx, z, cleanAct);
      this._pulseHits(fpBox, act, z, cls);
    }
    const compBox = this.querySelector("#companionBox");
    if (compBox && compBox.dataset && compBox.dataset.hexUp === hx) {
      this._renderAnalogIndicators(compBox, hx, z, cleanAct);
      this._pulseHits(compBox, act, z, cls);
    }

    this.querySelectorAll(`.rem-card[data-hex-up="${hx}"]`).forEach((cEl) => {
      if (!this._isSvgVisible(cEl)) return;
      cEl.classList.remove("mlrs-rf-pulse");
      void cEl.offsetWidth;
      cEl.classList.add("mlrs-rf-pulse");
      clearTimeout(cEl._rfT);
      cEl._rfT = setTimeout(() => cEl.classList.remove("mlrs-rf-pulse"), 1800);
    });
    if (typeof window.mlrsPulsePhysicalPress === "function") {
      const pairLnk = this._remotes.find((r) => String(r.linked_hex_id || "").toUpperCase() === hx);
      const remObj = this._remotes.find((r) => String(r.hex || "").toUpperCase() === hx); const bModObj = remObj ? this._resolveModel(remObj) : null; window.mlrsPulsePhysicalPress({ hex: hx, linkedHex: pairLnk ? String(pairLnk.hex || "").toUpperCase() : "", baseModelId: bModObj ? String(bModObj.baseModel || bModObj.base || bModObj.id || "").toUpperCase() : "", zone: z, action: act, value: rawVal, source: isRf ? "rf" : "ui", rootEl: this });
    }
    const toast = this.querySelector("#liveToast");
    if (toast) {
      toast.className = `live-toast ${isRf ? "rf" : "ui"} show`;
      toast.textContent = `${isRf ? "🟢 Physical RF" : "🟠 Virtual UI"} · ${hx} Z${z} -> ${act}${dispVal}`;
      clearTimeout(toast._t);
      toast._t = setTimeout(() => toast.classList.remove("show"), 1350);
    }
  }

  _bindHueWheelInteractive(svgEl) {
    const wg = this._wheelGeometry(svgEl);
    if (!wg) return;
    // Create one unified transparent annular hit ring on top of the rotated stroke arcs so pointer coordinates never suffer from rotate(145)!
    const ringHit = document.createElementNS(MBX_SVG_NS, "circle");
    ringHit.setAttribute("cx", wg.cx.toFixed(1));
    ringHit.setAttribute("cy", wg.cy.toFixed(1));
    ringHit.setAttribute("r", wg.rTrack.toFixed(1));
    ringHit.setAttribute("fill", "none");
    ringHit.setAttribute("stroke", "rgba(0,0,0,0.001)");
    ringHit.setAttribute("stroke-width", (wg.rOut - wg.rIn + 6).toFixed(1));
    ringHit.style.cursor = "crosshair";
    ringHit.style.touchAction = "none";
    svgEl.appendChild(ringHit);

    const emitFromPointer = (ev) => {
      const pt = this._svgRootPoint(svgEl, ev.clientX, ev.clientY);
      const visDeg = normDeg((Math.atan2(pt.y - wg.cy, pt.x - wg.cx) * 180) / Math.PI + 90);
      const hubHue = this._visualDegToHubHue(this._selHex, visDeg);
      this._baseAct = "hue";
      const curR = this._remotes.find((x)=>String(x.hex || "").toUpperCase()===this._selHex.toUpperCase());
      this._triggerVisualFeedback(this._selHex, "hue", this._selZone, "ui", hubHue, visDeg);
      this._mirrorVirtualAcrossPair(curR, "hue", hubHue, this._selZone);
      this._throttledSend(this._selHex, this._selZone, "hue", hubHue);
      this._updateYaml();
    };

    ringHit.onpointerdown = (ev) => {
      ev.stopPropagation(); ev.preventDefault();
      try { ringHit.setPointerCapture(ev.pointerId); } catch (_) {}
      ringHit._dragging = true;
      emitFromPointer(ev);
    };
    ringHit.onpointermove = (ev) => {
      if (!ringHit._dragging) return;
      ev.stopPropagation();
      if (ringHit._raf) return;
      ringHit._raf = requestAnimationFrame(() => { ringHit._raf = null; emitFromPointer(ev); });
    };
    const stop = (ev) => {
      if (!ringHit._dragging) return;
      ringHit._dragging = false;
      try { ringHit.releasePointerCapture(ev.pointerId); } catch (_) {}
    };
    ringHit.onpointerup = stop;
    ringHit.onpointercancel = stop;
  }

  _bindBarInteractive(svgEl, el, act) {
    const key = (act === "color_temp") ? "kelvin" : act;
    const emitFromPointer = (ev) => {
      const pt = this._svgRootPoint(svgEl, ev.clientX, ev.clientY);
      const bb = this._barBBox(el);
      if (!bb) return;
      const horiz = bb.width >= bb.height;
      const ratio = horiz ? (pt.x - bb.x) / bb.width : (bb.y + bb.height - pt.y) / bb.height;
      const pct = Math.round(Math.max(0, Math.min(1, ratio)) * 100);
      // Convert visual 0..100% -> Hub value (for kelvin, 0% left = 370 warm mireds, 100% right = 153 cool mireds)
      const sendVal = key === "kelvin" ? Math.round(370 - (pct / 100) * (370 - 153)) : (key === "saturation" ? Math.round(100 - pct) : pct);
      this._baseAct = act;
      const curR = this._remotes.find((x)=>String(x.hex || "").toUpperCase()===this._selHex.toUpperCase());
      this._triggerVisualFeedback(this._selHex, act, this._selZone, "ui", sendVal, pct);
      this._mirrorVirtualAcrossPair(curR, act, sendVal, this._selZone);
      this._throttledSend(this._selHex, this._selZone, act, sendVal);
      this._updateYaml();
    };

    el.style.touchAction = "none";
    el.onpointerdown = (ev) => {
      ev.stopPropagation(); ev.preventDefault();
      try { el.setPointerCapture(ev.pointerId); } catch (_) {}
      el._dragging = true;
      emitFromPointer(ev);
    };
    el.onpointermove = (ev) => {
      if (!el._dragging) return;
      ev.stopPropagation();
      if (el._raf) return;
      el._raf = requestAnimationFrame(() => { el._raf = null; emitFromPointer(ev); });
    };
    const stop = (ev) => {
      if (!el._dragging) return;
      el._dragging = false;
      try { el.releasePointerCapture(ev.pointerId); } catch (_) {}
    };
    el.onpointerup = stop;
    el.onpointercancel = stop;
  }

  _renderCalBanner() {
const box = this.querySelector("#calBanner");
if (!box) return;
const hx = this._selHex.toUpperCase();
const cal = this._calibrations[hx];
const w = this._calWizard;

if (!w || w.hex !== hx) {
  const hasWheel = cal && typeof cal.hueTopRaw === "number";
  const sKeys = cal && cal.sliders ? Object.keys(cal.sliders).map((k) => `${k}[${cal.sliders[k].min}..${cal.sliders[k].max}]`) : [];
  box.innerHTML = `
    <div style="display:flex;justify-content:center;gap:6px;align-items:center;flex-wrap:wrap;margin-top:8px;">
      <button id="startCalBtn" class="sec" type="button" style="font-size:12px;padding:5px 10px;">
        🎯 ${hasWheel ? "Recalibrate Wheel" : "Calibrate Wheel + Sliders"}
      </button>
      <button id="calSlidersBtn" class="sec" type="button" style="font-size:12px;padding:5px 10px;">
        📏 Calibrate Sliders
      </button>
      ${(hasWheel || sKeys.length) ? `<button id="resetCalBtn" class="sec" type="button" style="font-size:11px;padding:4px 8px;">Reset</button>` : ""}
    </div>
    ${(hasWheel || sKeys.length) ? `<div class="meta" style="margin-top:4px;">${hasWheel ? `Wheel: 12h=${Math.round(cal.hueTopRaw)}° (${cal.hueDir === -1 ? "CCW" : "CW"})` : ""}${sKeys.length ? ` · Sliders: ${sKeys.join(", ")}` : ""}</div>` : ""}`;
  const sBtn = box.querySelector("#startCalBtn");
  if (sBtn) sBtn.onclick = () => {
    this._calWizard = { step: 1, hex: hx, stepEnteredAt: Date.now() };
    this._renderCalBanner();
    this._renderAnalogIndicators(this.querySelector("#faceplateBox"), hx, this._selZone);
  };
  const slBtn = box.querySelector("#calSlidersBtn");
  if (slBtn) slBtn.onclick = () => {
    this._calWizard = { step: 3, hex: hx, stepEnteredAt: Date.now() };
    this._renderCalBanner();
  };
  const rBtn = box.querySelector("#resetCalBtn");
  if (rBtn) rBtn.onclick = () => this._resetCalibration(hx);
  return;
}

const doneTxt = (w.doneSliders && w.doneSliders.length) ? `<div style="color:#16a34a;font-weight:700;margin-bottom:4px;">✓ Saved: ${w.doneSliders.join(", ")}</div>` : "";
const liveTxt = w.liveVal !== null && w.liveVal !== undefined ? `<div style="margin-top:4px;font-family:monospace;color:#0369a1;font-weight:700;">Live RF Value: ${w.liveVal}</div>` : "";
const prompts = {
  1: "Step 1: Touch & release <b>12 o'clock (Top)</b> on your physical Color Wheel...",
  2: "Step 2: Touch & release <b>3 o'clock (Right)</b> on your physical Color Wheel...",
  3: "<b>Left / Bottom End:</b> Touch the <b>Far-Left (or Bottom)</b> edge of your physical slider, then click <b>Lock Left End &rarr;</b>",
  4: `<b>Right / Top End:</b> Left locked (${w.sliderAct} = ${w.sliderMinRaw})! Now touch the <b>Far-Right (or Top)</b> edge of <b>${w.sliderAct}</b>, then click <b>Save Right End ✓</b>`
};
box.innerHTML = `
  <div style="margin-top:10px;padding:10px 12px;border-radius:10px;background:rgba(2,132,199,0.12);border:1px solid #38bdf8;font-size:12px;line-height:1.45;">
    ${doneTxt}
    <div>🎯 ${prompts[w.step]}</div>
    ${liveTxt}
    <div style="margin-top:7px;display:flex;justify-content:center;gap:8px;flex-wrap:wrap;">
      ${w.step === 1 && w.hueTopRaw !== undefined ? `<button id="lockTopBtn" type="button" style="padding:4px 11px;font-size:11px;">Lock 12h (${Math.round(w.hueTopRaw)}) &rarr;</button>` : ""}
      ${w.step === 2 && w._candRight !== undefined ? `<button id="lockRightBtn" type="button" style="padding:4px 11px;font-size:11px;">Lock 3h (${Math.round(w._candRight)}) &rarr;</button>` : ""}
      ${w.step === 3 && w.sliderMinRaw !== undefined && w.sliderMinRaw !== null ? `<button id="lockMinBtn" type="button" style="padding:4px 11px;font-size:11px;">Lock Left End (${w.sliderMinRaw}) &rarr;</button>` : ""}
      ${w.step === 4 && w.sliderMaxRaw !== undefined && w.sliderMaxRaw !== null ? `<button id="lockMaxBtn" type="button" style="padding:4px 11px;font-size:11px;">Save Right End (${w.sliderMaxRaw}) ✓</button>` : ""}
      ${w.step >= 3 ? `<button id="doneCalBtn" class="sec" type="button" style="padding:4px 10px;font-size:11px;">Finish</button>` : ""}
      <button id="cancelCalBtn" class="sec" type="button" style="padding:4px 10px;font-size:11px;">Cancel</button>
    </div>
  </div>`;

const lTop = box.querySelector("#lockTopBtn");
if (lTop) lTop.onclick = () => {
  clearTimeout(w._settleTimer);
  w.step = 2; w.liveVal = null; w.stepEnteredAt = Date.now();
  this._renderCalBanner();
};
const lRight = box.querySelector("#lockRightBtn");
if (lRight) lRight.onclick = () => {
  clearTimeout(w._settleTimer);
  const rightRaw = w._candRight;
  const cwDelta = normDeg(rightRaw - w.hueTopRaw);
  const ccwDelta = normDeg(w.hueTopRaw - rightRaw);
  const hueDir = Math.abs(cwDelta - 90) <= Math.abs(ccwDelta - 90) ? 1 : -1;
  const existing = this._calibrations[hx] || {};
  this._calibrations[hx] = Object.assign({}, existing, { hueTopRaw: w.hueTopRaw, hueDir });
  w.step = 3; w.liveVal = null; w.stepEnteredAt = Date.now();
  this._saveCalibration(hx);
  this._renderCalBanner();
};
const lMin = box.querySelector("#lockMinBtn");
if (lMin) lMin.onclick = () => {
  w.step = 4; w.sliderMaxRaw = null; w.liveVal = null; this._renderCalBanner();
};
const lMax = box.querySelector("#lockMaxBtn");
if (lMax) lMax.onclick = () => {
  if (Math.abs(w.sliderMaxRaw - w.sliderMinRaw) < 5) {
    w.liveVal = `Right (${w.sliderMaxRaw}) matches Left (${w.sliderMinRaw}) — touch the opposite Right/Top end first!`;
    this._renderCalBanner();
    return;
  }
  const existing = this._calibrations[hx] || {};
  const sliders = Object.assign({}, existing.sliders || {});
  sliders[w.sliderAct] = { min: w.sliderMinRaw, max: w.sliderMaxRaw };
  this._calibrations[hx] = Object.assign({}, existing, { sliders });
  w.doneSliders = (w.doneSliders || []).concat([`${w.sliderAct}[${w.sliderMinRaw}..${w.sliderMaxRaw}]`]);
  w.step = 3; w.sliderAct = null; w.sliderMinRaw = null; w.sliderMaxRaw = null; w.liveVal = null;
  this._saveCalibration(hx);
  this._renderCalBanner();
  this._refreshStudioView();
};
const dBtn = box.querySelector("#doneCalBtn");
if (dBtn) dBtn.onclick = () => { this._calWizard = null; this._renderCalBanner(); this._refreshStudioView(); };
const cBtn = box.querySelector("#cancelCalBtn");
if (cBtn) cBtn.onclick = () => { this._calWizard = null; this._renderCalBanner(); this._refreshStudioView(); };
this._renderAnalogIndicators(this.querySelector("#faceplateBox"), hx, this._selZone);
}

  _mountOverlays(box, r, curZ) {
    const svgEl = box.querySelector("svg");
    if (!svgEl || !r) return;
    const tz = normTouchZones(r.touch_zones);
    const zBit = curZ < 16 ? (1 << curZ) : 0x8000;

    if (tz.hue_ring.enabled && ((tz.hue_ring.zone_mask ?? 0xFFFF) & zBit)) {
      const wg = this._wheelGeometry(svgEl);
      if (wg && wg.rOut > 0) {
        const n = Math.min(12, Math.max(2, Number(tz.hue_ring.segments) || 6)), span = 360 / n, off = Number(tz.hue_ring.offset_deg || 0);
        const g = document.createElementNS(MBX_SVG_NS, "g");
        for (let i = 0; i < n; i++) {
          const sD = off + i * span, eD = sD + span, segAct = `hue_seg_${i + 1}`, lbl = (tz.hue_ring.labels || [])[i] || `Slice ${i + 1}`;
          const isSel = this._baseAct === segAct;
          const p = document.createElementNS(MBX_SVG_NS, "path");
          p.setAttribute("d", mbxWedgePath(wg.cx, wg.cy, wg.rIn, wg.rOut, sD, eD));
          p.setAttribute("fill", isSel ? "rgba(56,189,248,0.34)" : "rgba(15,23,42,0.16)");
          p.setAttribute("stroke", isSel ? "#38bdf8" : "#0f172a");
          p.setAttribute("stroke-width", isSel ? "2.5" : "1.5");
          p.setAttribute("class", "mbx-seg-hit");
          p.setAttribute("data-seg-act", segAct);
          p.style.cursor = "pointer";
          p.onclick = (ev) => {
            ev.stopPropagation();
            this._baseAct = segAct;
            this._triggerVisualFeedback(this._selHex, segAct, curZ, "ui", i + 1);
            this._throttledSend(this._selHex, curZ, segAct, i + 1);
            this._updateYaml();
          };
          const t = document.createElementNS(MBX_SVG_NS, "title"); t.textContent = `#${i + 1}: ${lbl} (${segAct})`; p.appendChild(t);
          g.appendChild(p);
          const lp = mbxPolar(wg.cx, wg.cy, wg.rTrack, sD + span / 2);
          const tx = document.createElementNS(MBX_SVG_NS, "text");
          tx.setAttribute("x", lp.x.toFixed(1)); tx.setAttribute("y", (lp.y + 3).toFixed(1));
          tx.setAttribute("text-anchor", "middle"); tx.setAttribute("font-size", "8.5");
          tx.setAttribute("font-weight", "800"); tx.setAttribute("fill", "#fff");
          tx.setAttribute("stroke", "#0f172a"); tx.setAttribute("stroke-width", "2.2");
          tx.setAttribute("paint-order", "stroke"); tx.style.pointerEvents = "none";
          tx.textContent = String(i + 1);
          g.appendChild(tx);
        }
        svgEl.appendChild(g);
      }
    }

    const bars = [
      { key: "cct_bar", sel: '.mbx-hit[data-act="kelvin"], .mbx-hit[data-act="color_temp"]', pfx: "cct_seg_" },
      { key: "sat_bar", sel: '.mbx-hit[data-act="saturation"]', pfx: "sat_seg_" },
      { key: "bri_bar", sel: '.mbx-hit[data-act="brightness"]', pfx: "bri_seg_" }
    ];
    bars.forEach(({ key, sel, pfx }) => {
      const cfg = tz[key];
      if (!cfg || !cfg.enabled || !((cfg.zone_mask ?? 0xFFFF) & zBit)) return;
      const barEl = svgEl.querySelector(sel);
      if (!barEl || !barEl.getBBox) return;
      const bb = barEl.getBBox();
      if (bb.width <= 0 || bb.height <= 0) return;
      const n = Math.min(12, Math.max(2, Number(cfg.segments) || 4));
      const horiz = bb.width >= bb.height;
      const g = document.createElementNS(MBX_SVG_NS, "g");
      for (let i = 0; i < n; i++) {
        const segAct = `${pfx}${i + 1}`, isSel = this._baseAct === segAct;
        const rx = horiz ? bb.x + (bb.width / n) * i : bb.x;
        const ry = horiz ? bb.y : bb.y + (bb.height / n) * i;
        const rw = horiz ? bb.width / n : bb.width;
        const rh = horiz ? bb.height : bb.height / n;
        const rc = document.createElementNS(MBX_SVG_NS, "rect");
        rc.setAttribute("x", rx.toFixed(1)); rc.setAttribute("y", ry.toFixed(1));
        rc.setAttribute("width", rw.toFixed(1)); rc.setAttribute("height", rh.toFixed(1));
        rc.setAttribute("rx", "3");
        rc.setAttribute("fill", isSel ? "rgba(56,189,248,0.34)" : "rgba(15,23,42,0.14)");
        rc.setAttribute("stroke", isSel ? "#38bdf8" : "#0f172a");
        rc.setAttribute("stroke-width", isSel ? "2.2" : "1.2");
        rc.setAttribute("class", "mbx-seg-hit");
        rc.setAttribute("data-seg-act", segAct);
        rc.style.cursor = "pointer";
        rc.onclick = (ev) => {
          ev.stopPropagation();
          this._baseAct = segAct;
          this._triggerVisualFeedback(this._selHex, segAct, curZ, "ui", i + 1);
          this._throttledSend(this._selHex, curZ, segAct, i + 1);
          this._updateYaml();
        };
        g.appendChild(rc);
      }
      svgEl.appendChild(g);
    });
  }

  _render() {
    this._entitiesPopulated = false;
    const cfg = (this._panel && this._panel.config) || {};
    const hubUrl = (cfg.hub_url || "http://milight-hub.local").replace(/\/+$/, "");
    const twinUrl = cfg.twin_url || `${window.location.protocol}//${window.location.hostname}:8588`;
    this.innerHTML = `
      <style>
        :host { display: block; height: 100%; box-sizing: border-box; }
        .app-shell {
          margin: 10px 14px; padding: 14px 16px; border-radius: 16px;
          background: var(--card-background-color); border: 1px solid var(--divider-color);
          box-shadow: 0 6px 24px rgba(0,0,0,0.06); font-family: var(--ha-font-family-body, var(--paper-font-body1_-_font-family, var(--mdc-typography-font-family, Roboto, Noto, system-ui, -apple-system, sans-serif))); -webkit-font-smoothing: antialiased;
          color: var(--primary-text-color); display: flex; flex-direction: column;
          height: calc(100vh - 22px); min-height: 680px; box-sizing: border-box; overflow: hidden;
        }
        @media (max-width: 1100px) { .app-shell { height: auto; overflow: visible; } }
        .hdr { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; padding-bottom: 10px; border-bottom: 1px solid var(--divider-color); margin-bottom: 10px; flex-shrink: 0; }
        .hdr h1 { margin: 0; font-size: 19px; font-weight: 800; letter-spacing: -0.01em; }
        .hdr p { margin: 2px 0 0; color: var(--secondary-text-color); font-size: 12px; }
        .actions, .pills { display: flex; gap: 7px; flex-wrap: wrap; align-items: center; }
        .app-shell button:not(.mlrs-tour-btn):not(.mlrs-tour-reopen):not(.mlrs-peel-btn) {
          padding: 7px 12px; border-radius: 8px; border: 1px solid var(--divider-color);
          background: var(--primary-color); color: var(--text-primary-color, #fff);
          cursor: pointer; font-weight: 700; font-size: 12px;
        }
        .app-shell button.sec, .app-shell .pill { background: var(--secondary-background-color); color: var(--primary-text-color); }
        .app-shell .pill.active { background: #0369a1; color: #fff; border-color: #0369a1; }

        .app-shell .mlrs-tour-bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; padding: 9px 14px; border-radius: 11px; border: 1px solid rgba(2,132,199,0.38); background: linear-gradient(135deg, rgba(2,132,199,0.10), rgba(15,23,42,0.03)); margin-bottom: 8px; font-size: 12px; }
        .app-shell .mlrs-tour-left { display: flex; align-items: center; gap: 10px; flex: 1; min-width: 240px; }
        .app-shell .mlrs-tour-icon { width: 32px; height: 32px; border-radius: 8px; background: #0369a1; color: #fff; display: flex; align-items: center; justify-content: center; font-size: 15px; flex-shrink: 0; }
        .app-shell .mlrs-tour-step-badge { display: inline-flex; padding: 2px 8px; border-radius: 999px; background: rgba(2,132,199,0.16); color: #0369a1; font-weight: 800; font-size:11.5px; text-transform: uppercase; margin-right: 6px; }
        .app-shell .mlrs-tour-dots { display: inline-flex; gap: 4px; align-items: center; margin-left: 8px; }
        .app-shell .mlrs-tour-dot { width: 6px; height: 6px; border-radius: 999px; background: rgba(100,116,139,0.35); }
        .app-shell .mlrs-tour-dot.on { width: 15px; background: #0369a1; }
        .app-shell .mlrs-tour-nav { display: flex; gap: 6px; align-items: center; }
        .app-shell button.mlrs-tour-btn { padding: 5px 10px; border-radius: 7px; border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); font-weight: 700; font-size: 11.5px; }
        .app-shell button.mlrs-tour-btn.demo { background: #0369a1; border-color: #0369a1; color: #fff; }

        .status-line { display: flex; justify-content: space-between; align-items: center; font-size: 11.5px; color: var(--secondary-text-color); margin-bottom: 8px; flex-shrink: 0; }

        /* 3-Frame Internal Workspace */
        .workspace {
          display: grid; grid-template-columns: 245px minmax(440px, 1.25fr) minmax(390px, 560px);
          gap: 14px; flex: 1; min-height: 0; overflow: hidden;
        }
        @media (max-width: 1100px) { .workspace { grid-template-columns: 1fr; overflow: visible; } }
        .sub-frame {
          background: var(--secondary-background-color); border: 1px solid var(--divider-color);
          border-radius: 13px; padding: 12px; display: flex; flex-direction: column;
          min-height: 0; overflow-y: auto; box-sizing: border-box;
        }
        .sub-frame-hdr { display: flex; justify-content: space-between; align-items: center; gap: 6px; padding-bottom: 8px; margin-bottom: 10px; border-bottom: 1px solid var(--divider-color); flex-shrink: 0; }
        .sub-frame-title { font-size: 13.5px; font-weight: 800; margin: 0; }

        /* Left Frame: Vertical Remote Selector List */
        .rem-strip { display: flex; flex-direction: column; gap: 8px; overflow-y: auto; flex: 1; padding-right: 2px; }
        .rem-card { display: flex; align-items: center; gap: 10px; background: var(--card-background-color); border: 1.5px solid var(--divider-color); border-radius: 11px; padding: 8px 10px; cursor: pointer; transition: border-color .14s, box-shadow .14s; }
        .rem-card:hover { border-color: #38bdf8; }
        .rem-card.selected { border-color: #0369a1; box-shadow: 0 0 0 2px rgba(2,132,199,.20); }
        .rem-thumb { width: 42px; height: 64px; display: flex; align-items: center; justify-content: center; flex-shrink: 0; }
        .rem-thumb svg { max-width: 40px; max-height: 62px; width: auto; height: auto; pointer-events: none; }
        .rem-card h3 { margin: 0 0 2px; font-size: 13px; font-weight: 700; }
        .meta { font-size: 11.5px; color: var(--secondary-text-color); line-height: 1.35; }
        .telem-foot { margin-top: 3px; font-family: monospace; font-size:11.5px; color: var(--secondary-text-color); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

        .src-pill { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 999px; font-size:11.5px; font-weight: 800; border: 1px solid var(--divider-color); }
        .src-pill.rf { background: #dcfce7; color: #166534; border-color: #86efac; }
        .src-pill.ui { background: #fef3c7; color: #92400e; border-color: #fcd34d; }

        /* Center Frame: Peel-Back Faceplate Stage */
        #faceplateBox { display: flex; justify-content: center; align-items: center; flex: 1; min-height: 320px; max-height: calc(100vh - 290px); padding: 10px; box-sizing: border-box; user-select: none; overflow: hidden; }
        #haPeelStack, #haBareLayer, #haStencilLayer { max-height: 100%; max-width: 100%; display: flex; justify-content: center; align-items: center; }
        #faceplateBox svg { width: auto !important; height: clamp(300px, calc(100vh - 335px), 540px) !important; max-width: 96% !important; max-height: calc(100vh - 335px) !important; filter: drop-shadow(0 10px 22px rgba(0,0,0,.22)); }
        .mbx-hit { cursor: pointer; }
        .mbx-selected:not([data-act="hue"]):not([data-act="kelvin"]):not([data-act="color_temp"]):not([data-act="saturation"]):not([data-act="brightness"]) > rect,
        .mbx-selected:not([data-act="hue"]):not([data-act="kelvin"]):not([data-act="color_temp"]):not([data-act="saturation"]):not([data-act="brightness"]) > circle,
        rect.mbx-selected:not([data-act="kelvin"]):not([data-act="color_temp"]):not([data-act="saturation"]):not([data-act="brightness"]),
        circle.mbx-selected:not([data-act="hue"]) { stroke: #0369a1 !important; stroke-width: 2.4px !important; }
        .mbx-hit.fire-rf:not([data-act="hue"]):not([data-act="kelvin"]):not([data-act="color_temp"]):not([data-act="saturation"]):not([data-act="brightness"]) > rect,
        .mbx-hit.fire-rf:not([data-act="hue"]):not([data-act="kelvin"]):not([data-act="color_temp"]):not([data-act="saturation"]):not([data-act="brightness"]) > circle,
        rect.mbx-hit.fire-rf:not([data-act="kelvin"]):not([data-act="color_temp"]):not([data-act="saturation"]):not([data-act="brightness"]),
        circle.mbx-hit.fire-rf:not([data-act="hue"]),
        .mbx-seg-hit.fire-rf { fill: #86efac !important; stroke: #15803d !important; stroke-width: 3px !important; filter: drop-shadow(0 0 10px rgba(34,197,94,.85)) !important; }
        .mbx-hit.fire-ui:not([data-act="hue"]):not([data-act="kelvin"]):not([data-act="color_temp"]):not([data-act="saturation"]):not([data-act="brightness"]) > rect,
        .mbx-hit.fire-ui:not([data-act="hue"]):not([data-act="kelvin"]):not([data-act="color_temp"]):not([data-act="saturation"]):not([data-act="brightness"]) > circle,
        rect.mbx-hit.fire-ui:not([data-act="kelvin"]):not([data-act="color_temp"]):not([data-act="saturation"]):not([data-act="brightness"]),
        circle.mbx-hit.fire-ui:not([data-act="hue"]),
        .mbx-seg-hit.fire-ui { fill: #fde68a !important; stroke: #d97706 !important; stroke-width: 3px !important; filter: drop-shadow(0 0 10px rgba(245,158,11,.85)) !important; }
        .live-toast { min-height: 20px; margin-top: 4px; padding: 3px 10px; border-radius: 999px; font-size: 11px; font-weight: 700; text-align: center; opacity: 0; transition: opacity .15s; display: inline-block; }
        .live-toast.show { opacity: 1; }
        .live-toast.rf { background: #dcfce7; color: #166534; border: 1px solid #86efac; }
        .live-toast.ui { background: #fef3c7; color: #92400e; border: 1px solid #fcd34d; }
        .legend { display: flex; justify-content: center; gap: 10px; align-items: center; margin-top: 4px; font-size: 11px; color: var(--secondary-text-color); }

        /* Right Frame: Clean Tabbed Inspector */
        .insp-tabs { display: flex; gap: 5px; flex-wrap: wrap; background: var(--card-background-color); padding: 4px; border-radius: 10px; border: 1px solid var(--divider-color); margin-bottom: 12px; flex-shrink: 0; }
        .insp-tab { flex: 1; min-width: 115px; padding: 7px 10px !important; border-radius: 7px !important; border: none !important; background: transparent !important; color: var(--secondary-text-color) !important; font-size: 12px !important; font-weight: 800 !important; text-align: center; cursor: pointer; }
        .insp-tab.active { background: #0369a1 !important; color: #ffffff !important; box-shadow: 0 2px 6px rgba(2,132,199,0.25); }
        .insp-pane { background: var(--card-background-color); border: 1px solid var(--divider-color); border-radius: 11px; padding: 14px; flex: 1; overflow-y: auto; }

        .vis-ctrl-hero { display: flex; align-items: center; gap: 12px; padding: 10px 12px; border-radius: 11px; border: 1.5px solid rgba(56,189,248,0.45); background: rgba(2,132,199,0.07); margin-bottom: 12px; }
        .vis-keycap { width: 54px; height: 54px; border-radius: 11px; background: var(--card-background-color); border: 2px solid #0369a1; display: flex; flex-direction: column; align-items: center; justify-content: center; flex-shrink: 0; color: var(--primary-text-color); }
        .gest-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; margin: 6px 0 12px; }
        .gest-card { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 8px 10px; border-radius: 9px; border: 1.5px solid var(--divider-color); background: var(--secondary-background-color); cursor: pointer; }
        .gest-card.active, .app-shell .gest-card.pill.active { border-color: #0369a1 !important; background: #0369a1 !important; color: #ffffff !important; box-shadow: 0 3px 10px rgba(2,132,199,0.25); }
        .gest-card.active .meta, .app-shell .gest-card.pill.active .meta { color: #e0f2fe !important; font-weight: 600; }
        .gest-test-btn { padding: 4px 8px !important; font-size: 11px !important; border-radius: 6px !important; background: var(--card-background-color) !important; color: var(--primary-text-color) !important; border: 1px solid var(--divider-color) !important; }
        .dom-chips { display: flex; gap: 5px; flex-wrap: wrap; margin: 6px 0 8px; }
        .dom-chip { padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 700; border: 1px solid var(--divider-color); background: var(--secondary-background-color); color: var(--primary-text-color); cursor: pointer; }
        .dom-chip.active { background: #0369a1; color: #fff; border-color: #0369a1; }
        .act-tiles { display: grid; grid-template-columns: repeat(5, minmax(75px, 1fr)); gap: 6px; margin-top: 8px; }
        @media (max-width: 900px) { .act-tiles { grid-template-columns: repeat(2, 1fr); } }
        .act-tile { padding: 7px 6px; border-radius: 8px; border: 1.5px solid var(--divider-color); background: var(--secondary-background-color); color: var(--primary-text-color); font-size: 11.5px; font-weight: 700; text-align: center; cursor: pointer; }
        .act-tile.active { border-color: #15803d !important; background: #16a34a !important; color: #ffffff !important; box-shadow: 0 2px 8px rgba(22,163,74,0.28); }
        .saved-bind-list { margin-top: 10px; display: flex; flex-direction: column; gap: 5px; }
        .saved-bind-item { padding: 6px 10px; border-radius: 8px; background: rgba(22,163,74,0.09); border: 1px solid rgba(22,163,74,0.35); font-size: 11.5px; }

        .field-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(195px, 1fr)); gap: 10px; margin: 10px 0; }
        label { display: block; font-size:11.5px; font-weight: 700; color: var(--secondary-text-color); margin-bottom: 4px; text-transform: uppercase; letter-spacing: .04em; }
        select, input[type="text"] { width: 100%; box-sizing: border-box; padding: 7px 9px; border-radius: 8px; border: 1px solid var(--divider-color); background: var(--secondary-background-color); color: var(--primary-text-color); font-size: 12.5px; }
        .badge { display: inline-block; padding: 3px 10px; border-radius: 999px; background: #0369a1; color: #ffffff; font-weight: 800; font-size: 11px; }
        pre { background: var(--secondary-background-color); border: 1px solid var(--divider-color); border-radius: 8px; padding: 10px; overflow-x: auto; font-size: 11.5px; margin: 8px 0 0; }
      
      button, .btn, .pill-btn, [id*="Sync"], [id*="refreshBtn"], [id*="Stencil"] {
        transition: transform 0.1s ease, filter 0.15s ease, box-shadow 0.15s ease, background-color 0.2s ease !important;
      }
      button:hover:not(:disabled), .btn:hover:not(:disabled) { filter: brightness(1.07); }
      button:active:not(:disabled), .btn:active:not(:disabled) { transform: scale(0.95) !important; }
      .mrs-sync-flash-ok { background: #059669 !important; border-color: #059669 !important; color: #ffffff !important; box-shadow: 0 0 0 3px rgba(16,185,129,0.28) !important; }
      .mrs-sync-flash-warn { background: #d97706 !important; border-color: #d97706 !important; color: #ffffff !important; }
    
    </style>

      <div class="app-shell">
        <div class="hdr">
          <div>
            <h1>MiBoxer Visual Remote &amp; Panel Studio</h1>
            <p>1:1 finger-aligned reticles &amp; peelable capacitive stencils (<span class="src-pill rf">🟢 Physical RF</span> <span class="src-pill ui">🟠 Virtual UI</span>)</p>
          </div>
          <div class="actions">
            <label style="display:inline-flex;align-items:center;gap:5px;margin:0;text-transform:none;font-size:12px;cursor:pointer;">
              <input id="liveSendChk" type="checkbox" checked /> Live Dispatch
            </label>
            <button id="openSampleCatalogTopBtn" type="button" style="background:#0369a1;border-color:#0369a1;color:#fff;font-weight:700">🧩 Sample Remotes &amp; Stencils</button>
            <button id="openRecommenderWizBtn" type="button" style="background:#1e40af;border-color:#1e40af;color:#fff;font-weight:700">🪄 Recommend Remote</button>
            <button id="openRemoteDoctorBtn" type="button" style="background:#0f766e;color:#fff;border-color:#0d9488;font-weight:800;">🩺 Remote Doctor</button>
          <button id="openHubStencilStudioBtn" type="button" style="background:#0f172a;color:#fff;">🎨 Stencils</button>
            <button id="refreshBtn" type="button">🔄 Sync Remotes</button>
            <a href="${hubUrl}/#/remotes" target="_blank" rel="noreferrer" style="text-decoration:none;"><button class="sec" type="button">Hub #/remotes ↗</button></a>
            <button id="openTwinBtn" class="sec" type="button">🏠 3D Twin ↗</button>
          </div>
        </div>

        <!-- Dedicated Framed Guided Showcase Card -->
        <div id="mrsWorkflowLauncherMount"></div>
      <div id="haGuidedTourBar" style="flex-shrink:0;"></div>
        <div class="status-line"><span id="status">Loading registered remotes...</span></div>

        <!-- 3-Column Internal Resizing Workspace -->
        <style id="mlrsHaOverviewStyles">
  :host {
    --mlrs-font: var(--ha-font-family-body, var(--paper-font-body1_-_font-family, var(--mdc-typography-font-family, Roboto, Noto, system-ui, -apple-system, sans-serif)));
    --mlrs-heading: var(--ha-font-family-heading, var(--ha-font-family-body, var(--paper-font-headline_-_font-family, Roboto, Noto, system-ui, sans-serif)));
    --mlrs-mono: var(--ha-font-family-body, var(--paper-font-body1_-_font-family, var(--mdc-typography-font-family, Roboto, Noto, system-ui, -apple-system, sans-serif)));
  }
  
  .app-shell, .app-shell button, .app-shell input, .app-shell select, .app-shell textarea {
    font-family: var(--mlrs-font) !important;
    letter-spacing: normal;
  }
  .app-shell .ha-stat-chip, .app-shell .ha-telem-txt, .app-shell .ha-sl-val,
  .app-shell .ha-addr-tag, .app-shell .ha-rc-spec, .app-shell button.ha-pwr-pill {
    font-variant-numeric: tabular-nums;
  }
  /* Soften legacy Studio tab weights (800/900 -> HA native 500/600) */
  .app-shell h1, .app-shell h2, .app-shell h3, .app-shell .card-title {
    font-family: var(--mlrs-heading) !important;
    font-weight: 500 !important;
  }

  /* Collapse legacy 4-bar header clutter when on Overview tab! */
  .app-shell.ov-active { padding: 10px 14px !important; }
  .app-shell > .hdr,
  .app-shell > .status-line {
    display: none !important;
  }
  .app-shell.ov-active > .mlrs-tour-bar {
    display: none !important;
  }
  .app-shell { padding: 10px 14px !important; }

  /* Unified Single Top Navigation & Telemetry Bar */
  .app-shell .ha-ws-bar {
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
    padding: 6px 10px; margin-bottom: 10px; border-radius: 12px;
    background: var(--secondary-background-color, #f1f5f9);
    border: 1px solid var(--divider-color, #e2e8f0); flex-shrink: 0;
  }
  .app-shell .ha-ws-left { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .app-shell .ha-brand-badge {
    display: inline-flex; align-items: center; gap: 7px; font-weight: 600; font-size: 14px;
    color: var(--primary-text-color, #0f172a); letter-spacing: -0.01em; padding-right: 6px;
    border-right: 1px solid var(--divider-color, #cbd5e1);
  }
  .app-shell .ha-brand-tag {
    background: #e11d48; color: #fff; font-size:11.5px; font-weight: 600; padding: 2px 6px;
    border-radius: 5px; letter-spacing: 0.05em; font-family: var(--mlrs-mono);
  }
  .app-shell .ha-ws-seg {
    display: inline-flex; gap: 4px; background: var(--card-background-color, #ffffff);
    padding: 3px; border-radius: 9px; border: 1px solid var(--divider-color, #e2e8f0); flex-wrap: wrap;
  }
  .app-shell button.ha-ws-tab {
    padding: 5px 12px !important; border-radius: 7px !important; border: 1px solid transparent !important;
    background: transparent !important; color: var(--secondary-text-color, #475569) !important;
    font-weight: 500 !important; font-size: 12px !important; cursor: pointer;
    display: inline-flex; align-items: center; gap: 5px; transition: all .14s ease;
  }
  .app-shell button.ha-ws-tab:hover {
    color: var(--primary-text-color, #0f172a) !important;
    background: var(--secondary-background-color, #f1f5f9) !important;
  }
  .app-shell button.ha-ws-tab.active {
    background: var(--primary-color, #0369a1) !important; color: #ffffff !important;
    box-shadow: 0 2px 6px rgba(2, 132, 199, 0.28);
  }
  .app-shell button.ha-ws-tab.doctor-cta {
    background: rgba(15, 118, 110, 0.11) !important; color: #0f766e !important;
    border: 1px solid rgba(13, 148, 136, 0.34) !important;
  }
  .app-shell button.ha-ws-tab.doctor-cta:hover { background: #0f766e !important; color: #ffffff !important; }

  .app-shell .ha-ws-right { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .app-shell .ha-telem-strip { display: inline-flex; align-items: center; gap: 5px; flex-wrap: wrap; }
  .app-shell .ha-stat-chip {
    display: inline-flex; align-items: center; gap: 5px; padding: 3px 8px; border-radius: 999px;
    background: var(--card-background-color, #ffffff); border: 1px solid var(--divider-color, #e2e8f0);
    color: var(--primary-text-color, #0f172a); font-weight: 500; font-size:11.5px; font-family: var(--mlrs-mono);
  }
  .app-shell .ha-dot-ok { width: 6px; height: 6px; border-radius: 50%; background: #22c55e; display: inline-block; box-shadow:0 1px 2px rgba(15,23,42,0.08); }
  .app-shell .ha-dot-warn { width: 6px; height: 6px; border-radius: 50%; background: #f59e0b; display: inline-block; }

  .app-shell .ha-lang-seg {
    display: inline-flex; border-radius: 999px; border: 1px solid var(--divider-color, #cbd5e1);
    background: var(--card-background-color, #fff); padding: 2px; gap: 2px;
  }
  .app-shell button.ha-lang-btn {
    padding: 3px 8px !important; border-radius: 999px !important; font-size:11.5px !important; font-weight: 500 !important;
    border: none !important; background: transparent !important; color: var(--secondary-text-color, #475569) !important; cursor: pointer;
  }
  .app-shell button.ha-lang-btn.active {
    background: #0369a1 !important; color: #fff !important;
  }

  /* Compact Tools Popover Menu */
  .app-shell .ha-tools-wrap { position: relative; }
  .app-shell .ha-tools-menu {
    position: absolute; right: 0; top: calc(100% + 6px); z-index: 60; min-width: 220px;
    background: var(--card-background-color, #ffffff); border: 1px solid var(--divider-color, #cbd5e1);
    border-radius: 12px; box-shadow: 0 12px 30px rgba(15,23,42,0.16); padding: 6px;
    display: none; flex-direction: column; gap: 3px;
  }
  .app-shell .ha-tools-menu.open { display: flex; }
  .app-shell button.ha-tools-item {
    text-align: left; padding: 7px 10px !important; border-radius: 8px !important; border: none !important;
    background: transparent !important; color: var(--primary-text-color, #0f172a) !important;
    font-size: 12px !important; font-weight: 700 !important; display: flex; align-items: center; gap: 8px;
  }
  .app-shell button.ha-tools-item:hover { background: var(--secondary-background-color, #f1f5f9) !important; }

  /* Two-Column Split Overview Grid — Sized to fit all 8 Light Tiles above the fold at 100% zoom */
  
/* [MLRS_MOBILE_TABLET_RESPONSIVE_V1] */
@media (max-width: 768px) {
  .mbx-unified-nav, .ha-ws-header {
    flex-wrap: wrap !important; height: auto !important; padding: 8px 10px !important; gap: 6px !important;
  }
  .mbx-nav-tabs, .ha-ws-tabs {
    order: 3; width: 100% !important; overflow-x: auto !important;
    justify-content: flex-start !important; padding-bottom: 2px !important;
  }
  .hb-ov-grid-parity, .hb-ov-grid, .app-shell .ha-ov-grid {
    grid-template-columns: 1fr !important; gap: 10px !important;
  }
  .grid-2, .grid-3 { grid-template-columns: 1fr !important; }
  button, .ha-ws-tab, .mbx-tab-btn { min-height: 36px; }
}

  .app-shell .ha-ov-grid {
    display: grid; grid-template-columns: minmax(560px, 1.55fr) minmax(380px, 1.05fr);
    gap: 12px; flex: 1; min-height: 0; overflow: hidden;
  }
  @media (max-width: 1150px) {
    .app-shell .ha-ov-grid { grid-template-columns: 1fr; overflow: visible; }
  }
  .app-shell .ha-ov-col {
    background: var(--secondary-background-color, #f8fafc); border: 1px solid var(--divider-color, #e2e8f0);
    border-radius: 14px; padding: 10px 12px; display: flex; flex-direction: column;
    min-height: 0; overflow-y: auto; gap: 10px;
  }
  .app-shell .ha-ov-toolbar {
    display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;
    padding-bottom: 8px; border-bottom: 1px solid var(--divider-color, #e2e8f0); flex-shrink: 0;
  }
  .app-shell .ha-area-pills { display: flex; gap: 5px; flex-wrap: wrap; align-items: center; }
  .app-shell button.ha-area-pill {
    padding: 4px 11px !important; border-radius: 999px !important; font-size: 11.5px !important; font-weight: 500 !important;
    background: var(--card-background-color, #ffffff) !important; color: var(--primary-text-color, #0f172a) !important;
    border: 1px solid var(--divider-color, #cbd5e1) !important;
  }
  .app-shell button.ha-area-pill.active {
    background: #0f172a !important; color: #ffffff !important; border-color: #0f172a !important;
  }
  .app-shell button.ha-act-chip {
    padding: 4px 9px !important; border-radius: 8px !important; font-size: 11px !important; font-weight: 500 !important;
    background: var(--card-background-color, #ffffff) !important; color: var(--primary-text-color, #0f172a) !important;
    border: 1px solid var(--divider-color, #cbd5e1) !important;
  }
  .app-shell button.ha-act-chip:hover { border-color: var(--primary-color, #0369a1) !important; }

  /* Dense 3-Column Light Tile Grid (8 zones = 3 rows x ~126px = ~400px -> 100% visible without scrolling!) */
  .app-shell .ha-light-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(232px, 1fr)); gap: 9px;
  }
  .app-shell .ha-grp-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(275px, 1fr)); gap: 9px;
  }
  .app-shell .ha-sec-label {
    font-size:11.5px; font-weight: 600; color: var(--secondary-text-color, #475569);
    text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 5px; display: flex; align-items: center; gap: 6px;
  }

  /* High-Information Living-Aura Light Tile */
  .app-shell .ha-lt-card {
    position: relative; background: var(--card-background-color, #ffffff);
    border: 1.5px solid var(--divider-color, #e2e8f0); border-radius: 13px;
    padding: 9px 11px; display: flex; flex-direction: column; gap: 7px;
    transition: border-color .16s, box-shadow .16s; overflow: hidden;
  }
  .app-shell .ha-lt-card:hover { border-color: rgba(2, 132, 199, 0.48); }
  .app-shell .ha-lt-hdr { display: flex; align-items: flex-start; justify-content: space-between; gap: 6px; }
  .app-shell .ha-lt-title-wrap { min-width: 0; flex: 1; }
  .app-shell .ha-lt-title {
    font-size: 13px; font-weight: 600; color: var(--primary-text-color, #0f172a);
    line-height: 1.2; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .app-shell .ha-lt-meta-row {
    display: flex; align-items: center; gap: 5px; flex-wrap: wrap; margin-top: 3px;
  }
  .app-shell .ha-swatch-pill {
    display: inline-flex; align-items: center; gap: 4px; padding: 1.5px 6px; border-radius: 5px;
    border: 1px solid rgba(15,23,42,0.14); background: rgba(255,255,255,0.86);
    font-size:11.5px; font-weight: 600; color: #0f172a; line-height: 1.2;
  }
  .app-shell .ha-swatch-sq {
    width: 10px; height: 10px; border-radius: 3px; border: 1px solid rgba(0,0,0,0.2); flex-shrink: 0;
  }
  .app-shell .ha-telem-txt {
    font-family: var(--mlrs-mono); font-size:11.5px; font-weight: 500;
    color: var(--secondary-text-color, #475569);
  }
  .app-shell button.ha-mode-tag {
    padding: 1px 5px !important; border-radius: 4px !important; font-size:11.5px !important;
    font-weight: 500 !important; cursor: pointer; line-height: 1.3;
  }
  .app-shell button.ha-mode-tag.rgb {
    background: rgba(30, 64, 175, 0.16) !important; color: #1e3a8a !important; border: 1px solid rgba(30, 64, 175, 0.4) !important;
  }
  .app-shell button.ha-mode-tag.cct {
    background: rgba(245, 158, 11, 0.18) !important; color: #92400e !important; border: 1px solid rgba(245, 158, 11, 0.45) !important;
  }
  .app-shell button.ha-pwr-pill {
    padding: 3px 9px !important; border-radius: 999px !important; font-size:11.5px !important; font-weight: 600 !important;
    font-family: var(--mlrs-mono); background: var(--secondary-background-color, #f1f5f9) !important;
    color: var(--secondary-text-color, #475569) !important; border: 1px solid var(--divider-color, #cbd5e1) !important;
    min-width: 42px; flex-shrink: 0;
  }
  .app-shell .ha-lt-card.is-on button.ha-pwr-pill {
    background: #0f172a !important; color: #ffffff !important; border-color: #0f172a !important;
  }

  /* Row 2: Coin-Sized 2D Polar Hue/Saturation Disc + Stacked BRI & CCT Sliders */
  .app-shell .ha-coin-body {
    display: flex; align-items: center; gap: 10px;
  }
  .app-shell .ha-hue-coin {
    position: relative; width: 46px; height: 46px; border-radius: 50%; flex-shrink: 0;
    cursor: crosshair; touch-action: none; user-select: none;
    background:
      radial-gradient(circle, #ffffff 0%, rgba(255,255,255,0.88) 17%, rgba(255,255,255,0.38) 46%, rgba(255,255,255,0) 72%),
      conic-gradient(from 0deg, #ff0000 0deg, #ffff00 60deg, #00ff00 120deg, #00ffff 180deg, #0000ff 240deg, #ff00ff 300deg, #ff0000 360deg);
    border: 1.5px solid rgba(15,23,42,0.20);
    box-shadow: inset 0 0 4px rgba(0,0,0,0.12), 0 2px 6px rgba(15,23,42,0.10);
  }
  .app-shell .ha-coin-dot {
    position: absolute; width: 11px; height: 11px; border-radius: 50%;
    border: 2px solid #ffffff; box-shadow: 0 0 0 1.5px rgba(15,23,42,0.65), 0 1px 4px rgba(0,0,0,0.4);
    transform: translate(-50%, -50%); pointer-events: none; transition: background-color .08s;
  }
  .app-shell .ha-sliders-col {
    flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 5px;
  }
  .app-shell .ha-sl-row {
    display: flex; align-items: center; gap: 6px;
  }
  .app-shell .ha-sl-lbl {
    font-size:11.5px; font-weight: 600; color: var(--secondary-text-color, #475569);
    width: 24px; flex-shrink: 0; text-transform: uppercase;
  }
  .app-shell .ha-sl-val {
    font-family: var(--mlrs-mono); font-size:11.5px; font-weight: 600;
    color: var(--primary-text-color, #0f172a); width: 35px; text-align: right; flex-shrink: 0;
  }
  .app-shell input.ha-track {
    -webkit-appearance: none; appearance: none; flex: 1; min-width: 0; height: 8px;
    border-radius: 999px; outline: none; cursor: pointer; margin: 0;
    border: 1px solid rgba(15,23,42,0.14);
  }
  .app-shell input.ha-track::-webkit-slider-thumb {
    -webkit-appearance: none; appearance: none; width: 14px; height: 14px; border-radius: 50%;
    background: #ffffff; border: 2px solid #0f172a; box-shadow: 0 1px 3px rgba(0,0,0,0.3); cursor: pointer;
  }
  .app-shell input.ha-track.cct-track {
    background: linear-gradient(90deg, #bae6fd 0%, #fff8e7 50%, #f59e0b 100%);
  }

  /* Row 3: Micro Swatches + Protocol Address Footer */
  .app-shell .ha-lt-foot {
    display: flex; align-items: center; justify-content: space-between; gap: 4px;
    padding-top: 3px; border-top: 1px dashed rgba(148,163,184,0.28);
  }
  .app-shell .ha-micro-swatches { display: inline-flex; align-items: center; gap: 4px; }
  .app-shell button.ha-sw-dot {
    width: 14px !important; height: 14px !important; min-width: 14px !important; padding: 0 !important;
    border-radius: 50% !important; border: 1.5px solid rgba(255,255,255,0.9) !important;
    box-shadow: 0 0 0 1px rgba(15,23,42,0.22); cursor: pointer; transition: transform .12s;
  }
  .app-shell button.ha-sw-dot:hover { transform: scale(1.22); }
  .app-shell button.ha-night-chip {
    padding: 1px 5px !important; border-radius: 5px !important; font-size:11.5px !important; font-weight: 500 !important;
    background: var(--secondary-background-color, #f1f5f9) !important; color: var(--secondary-text-color, #475569) !important;
    border: 1px solid var(--divider-color, #cbd5e1) !important;
  }
  .app-shell .ha-addr-tag {
    font-family: var(--mlrs-mono); font-size:11.5px; color: var(--secondary-text-color, #475569);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }

  /* Right Column: Hub-Grade Color-Coded Peel-Back Remote Tiles */

  /* === Click-to-Expand Visual Color Guide Legend === */
  .mlrs-cg-btn {
    appearance: none; display: inline-flex; align-items: center; gap: 5px;
    padding: 4px 10px; border-radius: 999px; font-size: 11px; font-weight: 700;
    background: #ffffff; color: #334155; border: 1px solid rgba(148,163,184,0.42);
    cursor: pointer; transition: all 0.14s ease; box-shadow: 0 1px 2px rgba(15,23,42,0.04);
  }
  .mlrs-cg-btn:hover, .mlrs-cg-btn.open {
    border-color: #2563eb; color: #1e40af; background: #eff6ff;
  }
  .mlrs-cg-dots {
    display: inline-flex; align-items: center; gap: 2px;
  }
  .mlrs-cg-dots i {
    width: 7px; height: 7px; border-radius: 50%; display: inline-block;
  }
  .mlrs-cg-drawer {
    display: none; margin: 0 0 12px 0; padding: 11px 14px; border-radius: 13px;
    background: #ffffff; border: 1px solid rgba(30, 64, 175,0.32);
    box-shadow: 0 8px 22px -10px rgba(15,23,42,0.12);
  }
  .mlrs-cg-drawer.open { display: block; }
  .mlrs-cg-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px;
  }
  .mlrs-cg-col {
    display: flex; flex-direction: column; gap: 6px;
    padding: 8px 10px; border-radius: 10px; background: #f8fafc; border: 1px solid #e2e8f0;
  }
  .mlrs-cg-hdr {
    font-size:11.5px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.05em;
    color: #475569; padding-bottom: 4px; border-bottom: 1px solid #e2e8f0;
    display: flex; align-items: center; justify-content: space-between;
  }
  .mlrs-cg-row {
    display: flex; align-items: flex-start; gap: 8px; font-size: 11px; line-height: 1.35; color: #334155;
  }
  .mlrs-cg-sw {
    display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;
    min-width: 68px; padding: 1.5px 7px; border-radius: 999px; font-size:11.5px; font-weight: 700;
    border: 1px solid transparent; text-align: center; margin-top: 1px;
  }
  .mlrs-cg-sw.c-master { background: rgba(6,182,212,0.16); color: #0e7490; border-color: rgba(6,182,212,0.45); }
  .mlrs-cg-sw.c-sten-r { background: rgba(30, 64, 175,0.16); color: #1e40af; border-color: rgba(30, 64, 175,0.45); }
  .mlrs-cg-sw.c-sten-v { background: rgba(30, 64, 175,0.16); color: #1e40af; border-color: rgba(30, 64, 175,0.45); }
  .mlrs-cg-sw.c-phys   { background: rgba(14,165,233,0.16); color: #0369a1; border-color: rgba(14,165,233,0.45); }
  .mlrs-cg-sw.c-rfhot  { background: rgba(34,197,94,0.16); color: #15803d; border: 1.5px solid #22c55e; }
  .mlrs-cg-sw.c-cct    { background: #fffbeb; color: #b45309; border-color: #fcd34d; }
  .mlrs-cg-sw.c-rgb    { background: #eff6ff; color: #1e40af; border-color: #93c5fd; }
  .mlrs-cg-sw.c-aura   { background: linear-gradient(90deg, rgba(251,113,133,0.22), rgba(56,189,248,0.22)); color: #0f172a; border-color: #94a3b8; }


  /* === Miniature Animated 3D Crystal Smart-Device Chips (from twin3d.html Kinetic Engine v2) === */
  @keyframes mcFanSpin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
  @keyframes mcBulbRays { 0%, 100% { opacity: 0.42; transform: scale(0.93); } 50% { opacity: 1; transform: scale(1.09); } }
  @keyframes mcAirDown { 0% { transform: translateY(-1.6px); opacity: 0.2; } 50% { opacity: 1; } 100% { transform: translateY(2.4px); opacity: 0.15; } }
  @keyframes mcHeatUp { 0% { transform: translateY(2px); opacity: 0.2; } 50% { opacity: 1; } 100% { transform: translateY(-2.4px); opacity: 0.15; } }
  @keyframes mcCurtL { 0%, 100% { transform: translateX(0px); } 50% { transform: translateX(-2.1px); } }
  @keyframes mcCurtR { 0%, 100% { transform: translateX(0px); } 50% { transform: translateX(2.1px); } }
  @keyframes mcBlind { 0%, 100% { transform: translateY(0px); } 50% { transform: translateY(-2.5px); } }
  @keyframes mcEq1 { 0%, 100% { transform: scaleY(0.38); } 50% { transform: scaleY(1); } }
  @keyframes mcEq2 { 0%, 100% { transform: scaleY(0.96); } 45% { transform: scaleY(0.32); } }
  @keyframes mcEq3 { 0%, 100% { transform: scaleY(0.5); } 60% { transform: scaleY(1); } }
  @keyframes mcRadar { 0% { transform: scale(0.68); opacity: 0.95; } 100% { transform: scale(1.25); opacity: 0; } }

  .mc-strip {
    display: flex; align-items: center; gap: 4px; flex-wrap: wrap; min-height: 22px; margin-top: 2px;
  }
  .mc-chip {
    display: inline-flex; align-items: center; gap: 4px; height: 21px; padding: 0 7px 0 4px;
    border-radius: 7px; font-size:11.5px; font-weight: 700; line-height: 1;
    background: linear-gradient(135deg, rgba(var(--mc-rgb, 14,165,233), 0.16) 0%, rgba(255,255,255,0.88) 100%);
    border: 1px solid rgba(var(--mc-rgb, 14,165,233), 0.42);
    color: #0f172a; box-shadow: inset 0 1px 0 rgba(255,255,255,0.85), 0 1px 3px rgba(15,23,42,0.06);
    backdrop-filter: blur(4px); max-width: 128px;
  }
  .mc-chip .mc-ico {
    width: 14px; height: 14px; display: inline-flex; align-items: center; justify-content: center;
    color: rgb(var(--mc-rgb, 14,165,233)); flex-shrink: 0;
  }
  .mc-chip .mc-ico svg { width: 14px !important; height: 14px !important; display: block; overflow: visible; }
  .mc-chip .mc-lbl {
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: #1e293b;
  }
  .mc-chip.mc-more {
    padding: 0 6px; background: #f1f5f9; border-color: #cbd5e1; color: #475569; font-family: ui-monospace, Consolas, monospace;
  }
  .mc-chip.is-off {
    opacity: 0.66; background: rgba(248,250,252,0.82); border-color: rgba(148,163,184,0.38);
  }
  .mc-chip .mc-st {
    font-size:11.5px; font-weight: 800; padding: 1px 4px; border-radius: 4px;
    background: rgba(var(--mc-rgb, 14,165,233), 0.15); color: rgb(var(--mc-rgb, 14,165,233));
    font-family: ui-monospace, Consolas, monospace;
  }
  .mc-chip.is-off .mc-st { background: #e2e8f0; color: #475569; }
  .mc-chip.mc-empty {
    background: rgba(241,245,249,0.75); border: 1px dashed #cbd5e1; color: #475569; font-weight: 600; padding: 0 8px;
  }
  .mc-ico .k-fan-blades { transform-origin: 12px 12px; animation: mcFanSpin 2.6s linear infinite; }
  .mc-ico .k-rays { transform-origin: 12px 11px; animation: mcBulbRays 2.4s ease-in-out infinite; }
  .mc-ico .k-cool-w1, .mc-ico .k-cool-w2 { animation: mcAirDown 2.1s ease-in-out infinite; }
  .mc-ico .k-heat-w1, .mc-ico .k-heat-w2 { animation: mcHeatUp 2.1s ease-in-out infinite; }
  .mc-ico .k-curt-l { animation: mcCurtL 3.4s ease-in-out infinite; }
  .mc-ico .k-curt-r { animation: mcCurtR 3.4s ease-in-out infinite; }
  .mc-ico .k-blind-stack { animation: mcBlind 3.4s ease-in-out infinite; }
  .mc-ico .k-eq-1 { transform-origin: 9px 14.5px; animation: mcEq1 1.1s ease-in-out infinite; }
  .mc-ico .k-eq-2 { transform-origin: 12px 14.5px; animation: mcEq2 0.9s ease-in-out infinite; }
  .mc-ico .k-eq-3 { transform-origin: 15px 14.5px; animation: mcEq3 1.25s ease-in-out infinite; }
  .mc-ico .k-radar-1 { transform-origin: 12px 12px; animation: mcRadar 2.2s ease-out infinite; }

  .wb-jump-btn {
    appearance: none; display: inline-flex; align-items: center; gap: 5px;
    padding: 4px 11px; border-radius: 999px; font-size: 11px; font-weight: 800; cursor: pointer;
    transition: all 0.14s ease; white-space: nowrap;
  }
  .wb-jump-btn.lighting {
    background: linear-gradient(135deg, #ecfeff 0%, #cffafe 100%);
    color: #0e7490; border: 1px solid rgba(6,182,212,0.48);
  }
  .wb-jump-btn.lighting:hover { background: #a5f3fc; border-color: #0891b2; }
  .wb-jump-btn.smarthome {
    background: linear-gradient(135deg, #eff6ff 0%, #dbeafe 100%);
    color: #1e40af; border: 1px solid rgba(30, 64, 175,0.48);
  }
  .wb-jump-btn.smarthome:hover { background: #bfdbfe; border-color: #1d4ed8; }

  .app-shell .ha-rem-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(310px, 1fr)); gap: 9px;
  }
  .app-shell .ha-hub-rcard {
    border-radius: 13px; padding: 9px 11px; display: flex; flex-direction: column; gap: 8px;
    background: var(--card-background-color, #ffffff); border: 1.5px solid var(--divider-color, #cbd5e1);
    transition: box-shadow .16s, border-color .16s;
  }
.app-shell button.mlrs-cg-btn {
    background: linear-gradient(180deg, #ffffff 0%, #f8fafc 100%) !important;
    color: #334155 !important;
    border: 1px solid rgba(148,163,184,0.45) !important;
    border-radius: 999px !important;
    padding: 4px 11px !important;
    font-size: 11px !important;
    font-weight: 700 !important;
    box-shadow: 0 1px 2px rgba(15,23,42,0.05) !important;
  }
  .app-shell button.mlrs-cg-btn:hover,
  .app-shell button.mlrs-cg-btn.open {
    background: linear-gradient(135deg, #eff6ff 0%, #dbeafe 100%) !important;
    color: #1e40af !important;
    border-color: rgba(30, 64, 175,0.5) !important;
  }
  .app-shell button.wb-jump-btn {
    border-radius: 999px !important;
    padding: 4px 12px !important;
    font-size: 11px !important;
    font-weight: 700 !important;
    box-shadow: 0 1px 2px rgba(15,23,42,0.05) !important;
  }
  .app-shell button.wb-jump-btn.lighting {
    background: linear-gradient(135deg, rgba(236,254,255,0.95) 0%, rgba(207,250,254,0.85) 100%) !important;
    color: #0e7490 !important;
    border: 1px solid rgba(6,182,212,0.45) !important;
  }
  .app-shell button.wb-jump-btn.lighting:hover {
    background: linear-gradient(135deg, #cffafe 0%, #a5f3fc 100%) !important;
    border-color: #0891b2 !important;
    color: #155e75 !important;
  }
  .app-shell button.wb-jump-btn.smarthome {
    background: linear-gradient(135deg, rgba(238,242,255,0.95) 0%, rgba(224,231,255,0.85) 100%) !important;
    color: #1e40af !important;
    border: 1px solid rgba(30, 64, 175,0.45) !important;
  }
  .app-shell button.wb-jump-btn.smarthome:hover {
    background: linear-gradient(135deg, #dbeafe 0%, #bfdbfe 100%) !important;
    border-color: #1d4ed8 !important;
    color: #1e3a8a !important;
  }
  .app-shell .ha-area-pills button.active,
  .app-shell button.ha-area-pill.active {
    background: rgba(15,23,42,0.08) !important;
    color: var(--primary-text-color, #0f172a) !important;
    border: 1px solid rgba(15,23,42,0.28) !important;
    font-weight: 700 !important;
  }


  /* === Frosted Crystal Pill Overrides (Defeats base .app-shell button solid cyan rule) === */
  .app-shell .ha-brand-crystal-pill {
    background: linear-gradient(135deg, rgba(14,165,233,0.12) 0%, rgba(30, 64, 175,0.12) 100%) !important;
    color: #0369a1 !important;
    border: 1px solid rgba(14,165,233,0.34) !important;
    padding: 3px 11px !important;
    border-radius: 999px !important;
    font-size: 12px !important;
    font-weight: 700 !important;
    backdrop-filter: blur(6px);
  }
  .app-shell button.ha-ws-tab.active {
    background: linear-gradient(135deg, rgba(14,165,233,0.14) 0%, rgba(56,189,248,0.08) 100%) !important;
    color: #0369a1 !important;
    border: 1px solid rgba(14,165,233,0.42) !important;
    box-shadow: 0 1px 3px rgba(2,132,199,0.10) !important;
    font-weight: 700 !important;
  }
  .app-shell button.mlrs-cg-btn {
    background: linear-gradient(180deg, #ffffff 0%, #f8fafc 100%) !important;
    color: #334155 !important;
    border: 1px solid rgba(148,163,184,0.45) !important;
    border-radius: 999px !important;
    padding: 4px 11px !important;
    font-size: 11px !important;
    font-weight: 700 !important;
    box-shadow: 0 1px 2px rgba(15,23,42,0.05) !important;
  }
  .app-shell button.mlrs-cg-btn:hover,
  .app-shell button.mlrs-cg-btn.open {
    background: linear-gradient(135deg, #eff6ff 0%, #dbeafe 100%) !important;
    color: #1e40af !important;
    border-color: rgba(30, 64, 175,0.5) !important;
  }
  .app-shell button.wb-jump-btn {
    border-radius: 999px !important;
    padding: 4px 12px !important;
    font-size: 11px !important;
    font-weight: 700 !important;
    box-shadow: 0 1px 2px rgba(15,23,42,0.05) !important;
  }
  .app-shell button.wb-jump-btn.lighting {
    background: linear-gradient(135deg, rgba(236,254,255,0.95) 0%, rgba(207,250,254,0.85) 100%) !important;
    color: #0e7490 !important;
    border: 1px solid rgba(6,182,212,0.45) !important;
  }
  .app-shell button.wb-jump-btn.lighting:hover {
    background: linear-gradient(135deg, #cffafe 0%, #a5f3fc 100%) !important;
    border-color: #0891b2 !important;
    color: #155e75 !important;
  }
  .app-shell button.wb-jump-btn.smarthome {
    background: linear-gradient(135deg, rgba(238,242,255,0.95) 0%, rgba(224,231,255,0.85) 100%) !important;
    color: #1e40af !important;
    border: 1px solid rgba(30, 64, 175,0.45) !important;
  }
  .app-shell button.wb-jump-btn.smarthome:hover {
    background: linear-gradient(135deg, #dbeafe 0%, #bfdbfe 100%) !important;
    border-color: #1d4ed8 !important;
    color: #1e3a8a !important;
  }
  .app-shell .ha-area-pills button.active,
  .app-shell button.ha-area-pill.active {
    background: rgba(15,23,42,0.08) !important;
    color: var(--primary-text-color, #0f172a) !important;
    border: 1px solid rgba(15,23,42,0.28) !important;
    font-weight: 700 !important;
  }


  /* === Pure 2.4G RF vs Smart Mixed Group Color-Coding + Tinted Fixture SVGs === */
  .app-shell .ha-lt-card.mlrs-grp-pure-rf {
    border-top: 3.5px solid #0891b2 !important;
    box-shadow: 0 5px 16px -6px rgba(8, 145, 178, 0.24);
  }
  .app-shell .ha-lt-card.mlrs-grp-mixed-smart {
    border-top: 3.5px solid #1e40af !important;
    box-shadow: 0 6px 18px -6px rgba(30, 64, 175, 0.28);
  }
  .app-shell .mlrs-gkind-badge {
    display: inline-flex; align-items: center; gap: 4px; padding: 1.5px 7px; border-radius: 999px;
    font-size:11.5px; font-weight: 800; letter-spacing: 0.03em; text-transform: uppercase;
    margin-left: 6px; vertical-align: middle;
  }
  .app-shell .mlrs-gkind-badge.pure-rf {
    background: rgba(6, 182, 212, 0.13); color: #0e7490; border: 1px solid rgba(6, 182, 212, 0.42);
  }
  .app-shell .mlrs-gkind-badge.mixed-smart {
    background: linear-gradient(135deg, rgba(30, 64, 175, 0.16) 0%, rgba(30, 64, 175, 0.16) 100%);
    color: #1e40af; border: 1px solid rgba(30, 64, 175, 0.48);
  }
  .app-shell .mlrs-fx-summary {
    display: flex; flex-wrap: wrap; gap: 5px; align-items: center;
    padding: 5px 0 3px 0; margin-top: 4px; border-top: 1px dashed rgba(148, 163, 184, 0.28);
  }
  .app-shell .mlrs-fx-pill {
    display: inline-flex; align-items: center; gap: 4px; padding: 1.5px 7px; border-radius: 7px;
    font-size:11.5px; font-weight: 700; background: rgba(241, 245, 249, 0.85);
    color: #334155; border: 1px solid rgba(148, 163, 184, 0.34);
  }
  .app-shell .mlrs-fx-icon {
    width: 14px; height: 14px; display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;
  }
  .app-shell .mlrs-fx-icon svg { width: 14px; height: 14px; display: block; overflow: visible; }
  .app-shell .mlrs-vstrip.full-members {
    border-top: none; margin-top: 0; padding-top: 2px; gap: 4px;
  }
  .app-shell .mlrs-vchip.member-full {
    max-width: none !important; padding: 2.5px 8px 2.5px 6px; font-size:11.5px; color: #1e293b;
    background: rgba(255, 255, 255, 0.82); border: 1px solid rgba(var(--v-rgb, 6, 182, 212), 0.38);
  }
  .app-shell .ha-area-pill.grp-tab-pill {
    border-color: rgba(30, 64, 175, 0.42);
    background: linear-gradient(135deg, rgba(14, 165, 233, 0.09) 0%, rgba(30, 64, 175, 0.11) 100%);
    color: #1e3a8a; font-weight: 700;
  }
  .app-shell .ha-area-pill.grp-tab-pill.active {
    background: linear-gradient(135deg, #0369a1 0%, #2563eb 100%) !important;
    color: #ffffff !important; border-color: transparent !important;
  }
  .app-shell .mlrs-hidden-rems-note {
    grid-column: 1 / -1; display: flex; align-items: center; justify-content: space-between;
    gap: 8px; padding: 7px 12px; border-radius: 10px; font-size: 11px; color: #475569;
    background: rgba(241, 245, 249, 0.72); border: 1px dashed rgba(148, 163, 184, 0.45); margin-top: 2px;
  }

  /* === Hybrid Vendor Chips, Nested Sub-Group Badges & Group Composer Modal === */
  .app-shell .mlrs-vstrip {
    display: flex; flex-wrap: wrap; gap: 4px; align-items: center;
    padding: 4px 0 1px 0; border-top: 1px dashed rgba(148,163,184,0.28); margin-top: 3px;
  }
  .app-shell .mlrs-vchip {
    display: inline-flex; align-items: center; gap: 4px; padding: 2px 7px; border-radius: 999px;
    font-size:11.5px; font-weight: 600; line-height: 1.3;
    background: rgba(var(--v-rgb, 6, 182, 212), 0.10);
    color: rgb(var(--v-rgb, 6, 182, 212));
    border: 1px solid rgba(var(--v-rgb, 6, 182, 212), 0.34);
    max-width: 175px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .app-shell .mlrs-vchip.is-off { opacity: 0.52; filter: grayscale(0.35); }
  .app-shell .mlrs-vchip.is-subgrp {
    background: linear-gradient(135deg, rgba(30, 64, 175,0.14) 0%, rgba(30, 64, 175,0.12) 100%);
    color: #1e40af; border-color: rgba(30, 64, 175,0.42); font-weight: 700; cursor: pointer;
  }
  .app-shell .mlrs-vdot {
    width: 7px; height: 7px; border-radius: 50%; flex-shrink: 0;
    border: 1px solid rgba(15,23,42,0.18);
  }
  .app-shell .mlrs-vtag {
    font-size:11.5px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.03em;
    padding: 0 4px; border-radius: 4px; background: rgba(var(--v-rgb, 6, 182, 212), 0.15);
  }
  .app-shell button.mlrs-gedit-btn {
    padding: 2px 7px !important; border-radius: 999px !important; font-size:11.5px !important;
    font-weight: 700 !important; background: rgba(148,163,184,0.14) !important;
    color: var(--secondary-text-color, #475569) !important;
    border: 1px solid rgba(148,163,184,0.35) !important; margin-right: 5px; cursor: pointer;
  }
  .app-shell button.mlrs-gedit-btn:hover {
    background: rgba(30, 64, 175,0.14) !important; color: #1e40af !important; border-color: rgba(30, 64, 175,0.45) !important;
  }
  .mlrs-gcm-backdrop {
    position: fixed; inset: 0; z-index: 9999; background: rgba(15,23,42,0.48);
    backdrop-filter: blur(4px); display: flex; align-items: center; justify-content: center; padding: 16px;
  }
  .mlrs-gcm-modal {
    background: var(--card-background-color, #ffffff); color: var(--primary-text-color, #0f172a);
    width: min(760px, 96vw); max-height: 88vh; border-radius: 16px;
    border: 1px solid rgba(148,163,184,0.38); box-shadow: 0 22px 50px rgba(15,23,42,0.28);
    display: flex; flex-direction: column; overflow: hidden; font-family: system-ui, -apple-system, sans-serif;
  }
  .mlrs-gcm-hdr {
    padding: 13px 18px; border-bottom: 1px solid rgba(148,163,184,0.25);
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    background: linear-gradient(135deg, rgba(14,165,233,0.07) 0%, rgba(30, 64, 175,0.07) 100%);
  }
  .mlrs-gcm-body { padding: 14px 18px; overflow-y: auto; display: flex; flex-direction: column; gap: 13px; }
  .mlrs-gcm-sec {
    border: 1px solid rgba(148,163,184,0.28); border-radius: 11px; padding: 10px 12px;
    background: rgba(248,250,252,0.65);
  }
  .mlrs-gcm-sec-t { font-size: 11px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.04em; color: #475569; margin-bottom: 7px; display: flex; justify-content: space-between; align-items: center; }
  .mlrs-gcm-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(215px, 1fr)); gap: 6px; }
  .mlrs-gcm-item {
    display: flex; align-items: center; gap: 7px; padding: 6px 9px; border-radius: 9px;
    border: 1px solid rgba(148,163,184,0.32); background: #ffffff; cursor: pointer;
    font-size: 11.5px; transition: all 0.12s ease; user-select: none;
  }
  .mlrs-gcm-item.checked {
    border-color: rgba(30, 64, 175,0.62); background: rgba(238,242,255,0.85); box-shadow: 0 1px 4px rgba(30, 64, 175,0.12);
  }
  .mlrs-gcm-item.disabled { opacity: 0.45; cursor: not-allowed; }
  .mlrs-gcm-ftr {
    padding: 11px 18px; border-top: 1px solid rgba(148,163,184,0.25);
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
    background: rgba(248,250,252,0.9);
  }
  .app-shell .ha-hub-rcard.theme-master {
    border-color: rgba(6, 182, 212, 0.52);
    background: linear-gradient(135deg, rgba(6,182,212,0.07) 0%, var(--card-background-color,#fff) 55%);
  }
  .app-shell .ha-hub-rcard.theme-stencil-real {
    border-color: rgba(30, 64, 175, 0.52);
    background: linear-gradient(135deg, rgba(30, 64, 175,0.08) 0%, var(--card-background-color,#fff) 55%);
  }
  .app-shell .ha-hub-rcard.theme-stencil-virt {
    border-color: rgba(30, 64, 175, 0.50);
    background: linear-gradient(135deg, rgba(30, 64, 175,0.07) 0%, var(--card-background-color,#fff) 55%);
  }
  .app-shell .ha-hub-rcard.theme-phys {
    border-color: rgba(14, 165, 233, 0.48);
    background: linear-gradient(135deg, rgba(14,165,233,0.06) 0%, var(--card-background-color,#fff) 55%);
  }
  .app-shell .ha-hub-rcard.rf-hot {
    border-color: #22c55e !important;
    box-shadow: 0 0 0 3px rgba(34, 197, 94, 0.28) !important;
  }
  .app-shell .ha-rc-top {
    display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap;
  }
  .app-shell .ha-rc-role {
    display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 999px;
    font-size:11.5px; font-weight: 600; border: 1px solid transparent;
  }
  .theme-master .ha-rc-role { background: rgba(6,182,212,0.15); color: #0e7490; border-color: rgba(6,182,212,0.38); }
  .theme-stencil-real .ha-rc-role { background: rgba(30, 64, 175,0.15); color: #1e40af; border-color: rgba(30, 64, 175,0.38); }
  .theme-stencil-virt .ha-rc-role { background: rgba(30, 64, 175,0.15); color: #1e40af; border-color: rgba(30, 64, 175,0.38); }
  .theme-phys .ha-rc-role { background: rgba(14,165,233,0.15); color: #0369a1; border-color: rgba(14,165,233,0.38); }

  .app-shell .ha-rc-peel-pill {
    display: inline-flex; align-items: center; gap: 4px; padding: 1px 7px; border-radius: 999px;
    background: rgba(30, 64, 175, 0.10); border: 1px solid rgba(30, 64, 175, 0.32);
    font-size:11.5px; font-weight: 600; color: #1e40af;
  }
  .app-shell .ha-rc-peel-pill input[type="range"] {
    width: 46px; height: 4px; accent-color: #1e40af; cursor: pointer; margin: 0;
  }
  .app-shell .ha-rc-body { display: flex; align-items: center; gap: 10px; }
  .app-shell .ha-rc-art {
    position: relative; width: 58px; height: 74px; border-radius: 10px; flex-shrink: 0;
    background: var(--secondary-background-color, #f8fafc); border: 1px solid var(--divider-color, #e2e8f0);
    display: flex; align-items: center; justify-content: center; overflow: hidden; padding: 3px;
  }
  .app-shell .ha-rc-art {
    position: relative; width: 64px; height: 84px; border-radius: 10px; flex-shrink: 0;
    background: var(--secondary-background-color, #f8fafc); border: 1px solid var(--divider-color, #e2e8f0);
    overflow: hidden;
  }
  .app-shell .ha-rc-art-layer {
    position: absolute; top: 3px; left: 3px; right: 3px; bottom: 3px;
    display: flex; align-items: center; justify-content: center; overflow: hidden;
    will-change: clip-path;
  }
  .app-shell .ha-rc-art-layer.js-stencil-layer {
    z-index: 2;
  }
  .app-shell .ha-rc-art-layer svg, .app-shell .ha-rc-art-layer img {
    width: 100% !important; height: 100% !important; max-width: 100%; max-height: 100%; object-fit: contain; display: block;
  }
  .app-shell .ha-rc-info { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
  .app-shell .ha-rc-name {
    font-size: 13px; font-weight: 600; color: var(--primary-text-color, #0f172a);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .app-shell .ha-rc-spec {
    font-family: var(--mlrs-mono); font-size:11.5px; color: var(--secondary-text-color, #475569);
  }
  .app-shell .ha-rc-badges { display: flex; gap: 4px; flex-wrap: wrap; margin-top: 1px; }
  .app-shell .ha-rc-area {
    padding: 1px 6px; border-radius: 5px; font-size:11.5px; font-weight: 600;
    background: rgba(16, 185, 129, 0.12); color: #047857; border: 1px solid rgba(16, 185, 129, 0.32);
  }
  .app-shell .ha-rc-foot {
    display: flex; align-items: center; justify-content: space-between; gap: 6px;
    padding-top: 6px; border-top: 1px solid rgba(148,163,184,0.22); font-size:11.5px;
  }
  .app-shell .ha-rc-summary {
    color: var(--secondary-text-color, #475569); font-size:11.5px; font-weight: 600;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }

  .app-shell .ha-ws-bar { position: sticky; top: 0; z-index: 5000 !important; overflow: visible !important; }
  .app-shell .ha-tools-menu { z-index: 9999 !important; }
  .app-shell #haSmartHomeWbBtn, .app-shell #haLightingWbBtn { display: none !important; }

  .app-shell #haColorGuideToggleBtn, .app-shell #haRefreshLightsBtn { display: none !important; }
  .app-shell .ha-light-grid { grid-template-columns: repeat(auto-fill, minmax(215px, 1fr)) !important; gap: 8px !important; }

  /* [MLRS_HA_CLEAN_TOP_AND_CARD_HDR_V1] Hide cluttered telemetry pills from top rail & pin Night+Hex top-right! */
  .app-shell #haHubTelemStrip { display: none !important; }
  .app-shell .ha-rc-top {
    display: flex !important;
    flex-wrap: nowrap !important;
    align-items: center !important;
    justify-content: space-between !important;
    gap: 6px !important;
    min-width: 0 !important;
  }
  .app-shell .ha-rc-top > :first-child {
    min-width: 0 !important;
    overflow: hidden !important;
    text-overflow: ellipsis !important;
    white-space: nowrap !important;
    flex-shrink: 1 !important;
  }
  .app-shell .ha-rc-top > :last-child {
    display: inline-flex !important;
    flex-wrap: nowrap !important;
    align-items: center !important;
    gap: 4px !important;
    flex-shrink: 0 !important;
    margin-left: auto !important;
    white-space: nowrap !important;
  }


  /* [MLRS_HA_SIMPLE_DETAIL_TOGGLE_V1] Hide hex badges on Light & Remote tiles unless data-show-hex="1"! */
  .app-shell:not([data-show-hex="1"]) .ha-rc-hex,
  .app-shell:not([data-show-hex="1"]) .ha-lz-hex,
  .app-shell:not([data-show-hex="1"]) [data-hex-badge],
  .app-shell:not([data-show-hex="1"]) .mlrs-hex-chip {
    display: none !important;
  }

</style>
<!-- === MLRS_HA_WORKSPACE_NAV_START === -->
          <div class="ha-ws-bar" data-mlrs-no-frag="1">
            <div class="ha-ws-left">
              <div class="ha-brand-badge">
                <span class="ha-brand-tag">MIBOXER</span>
                <span id="haBrandTitle" class="ha-brand-crystal-pill">🏠 Smart Home Studio</span>
              </div>
              <div class="ha-ws-seg">
                <button type="button" class="ha-ws-tab active" id="haTabOverviewBtn">💡 Overview</button>
                <button type="button" class="ha-ws-tab" id="haTabStudioBtn">🎛️ Remotes</button>
                <button type="button" class="ha-ws-tab" id="haTopStencilBtn">🎨 Stencils</button>
                <button type="button" class="ha-ws-tab" id="haTab3dRoomsBtn">🏠 3D Home</button>
              </div>
            </div>
            <div class="ha-ws-right">
              <div class="ha-telem-strip" id="haHubTelemStrip"></div>
              <button type="button" class="mlrs-cg-btn" id="haTopGuideBtn" onclick="const d=this.getRootNode().querySelector('#haColorGuideDrawer');if(d)d.classList.toggle('open');" style="height:30px;padding:0 11px;border-radius:999px;font-size:11.5px;font-weight:700;cursor:pointer;"><span class="mlrs-cg-dots"><i style="background:#06b6d4"></i><i style="background:#2563eb"></i><i style="background:#1e40af"></i><i style="background:#f59e0b"></i></span> Guide</button>
              <div class="ha-tools-wrap" style="position:relative;z-index:6000;">
                <button type="button" class="ha-act-chip" id="haToolsMenuBtn" style="font-weight:800;">🧰 Tools ▾</button>
                <div class="ha-tools-menu" id="haToolsDropdown" style="z-index:9999;min-width:250px;">
                  <div style="padding:4px 10px 2px;font-size:11.5px;font-weight:800;color:#475569;text-transform:uppercase;letter-spacing:0.05em;">Hub Lighting &amp; Zones</div>
                  <button type="button" class="ha-tools-item" id="haToolsAddHubZoneBtn">➕ Add &amp; Pair 2.4 GHz Bulb Zone</button>
                  <button type="button" class="ha-tools-item" id="haToolsAddGroupBtn">✨ Compose Multi-Zone Light Group</button>
                  <div style="margin:4px 0;border-top:1px solid #e2e8f0;"></div>
                  <div style="padding:4px 10px 2px;font-size:11.5px;font-weight:800;color:#475569;text-transform:uppercase;letter-spacing:0.05em;">Remotes, Stencils &amp; RF</div>
                  <button type="button" class="ha-tools-item" data-proxy-btn="openCatalogBtn">🧩 Sample Remotes &amp; Stencils</button>
                  <button type="button" class="ha-tools-item" data-proxy-btn="openRecommendBtn">🪄 Recommend Remote Wizard</button>
                  <button type="button" class="ha-tools-item" id="haTabDoctorBtn">🩺 RF Packet Sniffer &amp; Doctor</button>
                  <div style="margin:4px 0;border-top:1px solid #e2e8f0;"></div>
                  <div style="padding:4px 10px 2px;font-size:11.5px;font-weight:800;color:#475569;text-transform:uppercase;letter-spacing:0.05em;">Sync &amp; Hardware</div>
                  <button type="button" class="ha-tools-item" id="haToolsToggleHexBtn" onclick="const r=this.getRootNode().host; if(r&&r._toggleHaTechIds)r._toggleHaTechIds(); event.stopPropagation();">🔍 Detailed View (Hex &amp; IDs): <strong id="haHexStateLbl" style="margin-left:4px;color:#475569;">OFF</strong></button>
                  <button type="button" class="ha-tools-item" id="haToolsRefreshLightsBtn" onclick="const r=this.getRootNode().host; if(r&&typeof r._loadOverviewLights==='function')r._loadOverviewLights(); this.closest('.ha-tools-menu').classList.remove('open');">🔄 Refresh Live Bulb States</button>
                  <button type="button" class="ha-tools-item" data-proxy-btn="syncBtn">🔄 Sync Remotes &amp; Zones from Hub</button>
                  <button type="button" class="ha-tools-item" id="haToolsAboutStatusBtn" onclick="const r=this.getRootNode().host; if(window.openStudioAboutStatusModal)window.openStudioAboutStatusModal({platformName:'Home Assistant — Smart Home Studio',hubIp:(r&&r._hubIp)||'192.168.7.121'}); this.closest('.ha-tools-menu').classList.remove('open');">ℹ️ About &amp; Hub Connection Status</button>
                  <button type="button" class="ha-tools-item" id="haOpenHubExtBtn">⚙️ Open Standalone Hub Console ↗</button>
                </div>
              </div>
              <div class="ha-lang-seg">
                <button type="button" class="ha-lang-btn" id="haLangEnBtn">EN</button>
                <button type="button" class="ha-lang-btn" id="haLangZhBtn">简体中文</button>
              </div>
            </div>
          </div>
<!-- === MLRS_HA_WORKSPACE_NAV_END === -->
<!-- === MLRS_HA_3D_WORKSPACE_PANE_START === -->
          <div id="ha3dRoomsWorkspace" data-mlrs-no-frag="1" style="display:none;margin-top:8px;border:1px solid #cbd5e1;border-radius:14px;overflow:hidden;background:#0f172a;box-shadow:0 10px 28px rgba(15,23,42,0.14);">
            <div style="display:flex;justify-content:space-between;align-items:center;padding:8px 14px;background:#1e293b;color:#f8fafc;font-size:12px;flex-wrap:wrap;gap:8px;border-bottom:1px solid #334155;">
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <strong style="font-size:13px;">🏠 3D Smart Home Virtual Rooms</strong>
                <span style="font-size:11px;color:#94a3b8;">6px Jewel Anchor Dots &bull; Non-Overlapping SVG Leader-Line Callouts</span>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
                <button type="button" class="ha3d-room-pill" data-port="8588" style="padding:4px 10px;border-radius:7px;border:1px solid #ea580c;background:#ea580c;color:#fff;font-size:11.5px;font-weight:700;cursor:pointer;">🟠 MiBoxer Estate (:8588)</button>
                <button type="button" class="ha3d-room-pill" data-port="8589" style="padding:4px 10px;border-radius:7px;border:1px solid #475569;background:#0f172a;color:#e2e8f0;font-size:11.5px;font-weight:700;cursor:pointer;">🔵 Alexa 21-Type (:8589)</button>
                <button type="button" class="ha3d-room-pill" data-port="8590" style="padding:4px 10px;border-radius:7px;border:1px solid #475569;background:#0f172a;color:#e2e8f0;font-size:11.5px;font-weight:700;cursor:pointer;">🟢 Google 25-Type (:8590)</button>
                <button type="button" id="ha3dLabelsModeBtn" style="padding:4px 10px;border-radius:7px;border:1px solid #38bdf8;background:#0c4a6e;color:#e0f2fe;font-size:11.5px;font-weight:700;cursor:pointer;">🏷️ Labels: All Leader Lines</button>
                <button type="button" id="ha3dPopExtBtn" style="padding:4px 10px;border-radius:7px;border:1px solid #475569;background:#334155;color:#f8fafc;font-size:11.5px;font-weight:700;cursor:pointer;">↗ Fullscreen</button>
              </div>
            </div>
            <iframe id="ha3dRoomsFrame" style="width:100%;height:calc(100vh - 140px);min-height:640px;border:0;display:block;background:#0f172a;" allow="autoplay; fullscreen"></iframe>
          </div>
<!-- === MLRS_HA_3D_WORKSPACE_PANE_END === -->
<!-- === MLRS_HA_OVERVIEW_PANE_START === -->
          <div class="ha-ov-grid" id="haOverviewWorkspace" data-mlrs-no-frag="1">
            <div class="mlrs-cg-drawer" id="haColorGuideDrawer" style="grid-column:1/-1;margin-bottom:4px;"></div>
            <div class="ha-ov-col">
              <div class="ha-ov-toolbar">
                <div class="ha-area-pills" id="haAreaFilterBar"></div>
                <div style="display:flex;gap:5px;flex-wrap:wrap;">
                  <button type="button" class="ha-act-chip" id="haMasterAllOnBtn">☀️ All ON</button>
                  <button type="button" class="ha-act-chip" id="haMasterWarmBtn">🕯️ Warm</button>
                  <button type="button" class="ha-act-chip" id="haMasterOffBtn">⚫ All OFF</button>
                </div>
              </div>

              <div>
                <div class="ha-sec-label" id="haZonesSectionHdr">💡 Paired 2.4 GHz Bulb Zones</div>
                <div class="ha-light-grid" id="haLightZonesGrid"></div>
              </div>

              <div id="haCustomGroupsSection" style="padding-top:6px;border-top:1px solid var(--divider-color,#e2e8f0);">
                <div class="ha-ov-toolbar" style="margin-bottom:6px;">
                  <div class="ha-sec-label" id="haCustomGroupsHdr" style="margin:0;">✨ Smart &amp; Multi-Zone Lighting Groups</div>
                  <button type="button" class="wb-jump-btn smarthome" id="haComposeGroupBtn">✨ <span id="haComposeGroupLbl">+ Compose Hybrid / Nested Group</span></button>
                </div>
                <div class="ha-grp-grid" id="haCustomGroupsGrid"></div>
              </div>

              <div id="haLightingRemotesSection" style="display:none;padding-top:8px;border-top:1px solid var(--divider-color,#cbd5e1);">
                <div class="ha-ov-toolbar" style="margin-bottom:6px;">
                  <div class="ha-sec-label" id="haLightingRemsHdr" style="margin:0;">📡 Paired 2.4 GHz Lighting Remotes</div>
                  <button type="button" class="wb-jump-btn lighting" id="haLightingWbBtn">💡 <span id="haLightingWbLbl">Lighting Remote Setup →</span></button>
                </div>
                <div class="ha-rem-grid" id="haLightingRemotesDock"></div>
              </div>
            </div>

            <div class="ha-ov-col">
              <div class="ha-ov-toolbar">
                <div>
                  <div style="font-size:14px;font-weight:700;" id="haOvRemotesTitle">🎛️ Smart Home Remotes &amp; Stencil Panels</div>
                </div>
                <div style="display:flex;gap:5px;align-items:center;">
                  <button type="button" class="wb-jump-btn smarthome" id="haSmartHomeWbBtn">🎛️ <span id="haSmartHomeWbLbl">Smart Home Remote Setup →</span></button>
                </div>
              </div>
              <div class="ha-rem-grid" id="haOverviewRemotesDock"></div>
            </div>
          </div>
<!-- === MLRS_HA_OVERVIEW_PANE_END === -->
          <div class="workspace" id="haStudioWorkspace" style="display:none;"><style>.app-shell{height:auto!important;min-height:100%!important;overflow-y:auto!important}#haStudioWorkspace{grid-template-columns:minmax(0,1fr)!important;height:auto!important;overflow:visible!important;padding-bottom:18px}#haStudioWorkspace>.sub-frame{display:none!important}</style><div id="haSmartWorkbenchHost" style="grid-column:1/-1;width:100%"></div>
          <!-- FRAME 1: Remotes Sidebar -->
          <div class="sub-frame">
            <div class="sub-frame-hdr" style="flex-direction:column;align-items:stretch;gap:6px;">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
                <h3 class="sub-frame-title">1. Remotes &amp; Stencils</h3>
                <button type="button" id="openSampleLabSideBtn" style="padding:3px 8px;font-size:11.5px;background:#0369a1;border-color:#0369a1;color:#fff;">🧩 All Samples</button>
              </div>
              <div id="remFilterTabs" style="display:grid;grid-template-columns:1fr 1fr 1.2fr;gap:4px;">
                <button type="button" class="sec pill active" data-rfilt="all" style="padding:3px 5px;font-size:11.5px;">All</button>
                <button type="button" class="sec pill" data-rfilt="hub" style="padding:3px 5px;font-size:11.5px;">My Hub</button>
                <button type="button" class="sec pill" data-rfilt="samples" style="padding:3px 5px;font-size:11.5px;">✨ Samples</button>
              </div>
            </div>
            <div id="remStrip" class="rem-strip"></div>
          </div>

          <!-- FRAME 2: Interactive Peel-Back Faceplate Stage -->
          <div class="sub-frame" style="text-align:center;">
            <div class="sub-frame-hdr">
              <div style="text-align:left;min-width:0;">
                <h3 class="sub-frame-title" id="fpTitle" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">Hardware Faceplate</h3>
                <div id="fpSub" class="meta" style="font-size:11px;">Click or drag wheel, sliders, or stencil pads</div>
              </div>
              <span id="fpSrcPill" class="src-pill ui">🟠 Ready</span>
            </div>
            <div id="fpPrimaryTag" style="font-size:11px;font-weight:700;margin-bottom:4px;"></div>
            <div id="haPairModeTabs" style="margin-bottom:6px;"></div>
            <div id="faceplateBox"></div>
            <div id="companionWrap" style="display:none;"><div id="companionBox"></div></div>
            <div class="legend">
              <span>🟢 RF Touch</span><span>&middot;</span><span>🟠 Virtual Click</span>
            </div>
            <div><span id="liveToast" class="live-toast"></span></div>
          </div>

          <!-- FRAME 3: Tabbed Focused Inspector (One Task at a Time!) -->
          <div class="sub-frame">
            <div class="insp-tabs" id="haInspTabs">
              <button type="button" class="insp-tab active" data-itab="mapper">🎯 1. Button Mapper</button>
              <button type="button" class="insp-tab" data-itab="link">🔗 2. Hardware Link &amp; Calibrate</button>
              <button type="button" class="insp-tab" data-itab="pod">🖨️ 3. Stencil &amp; 1:1 Print / POD</button>
              <button type="button" class="insp-tab" data-itab="yaml">📄 4. YAML</button>
            </div>

            <!-- TAB 1: Visual Button Mapper -->
            <div class="insp-pane" data-ipane="mapper">
              <div class="vis-ctrl-hero">
                <div class="vis-keycap" id="visKeycapBox">🔘</div>
                <div style="flex:1;min-width:0;">
                  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                    <strong id="visCtrlTitle" style="font-size:13.5px;">Zone 1 · ON Button</strong>
                    <span id="selSummary" class="badge"></span>
                  </div>
                  <div id="visCtrlHint" class="meta" style="margin-top:2px;">Click any pad, zone, or wheel slice on the center faceplate to select it.</div>
                </div>
              </div>

              <label>Step A — Choose Gesture &amp; Click ▶ Test to Simulate Live</label>
              <div class="gest-grid" id="tapPills">
                <div class="gest-card active pill" data-tap="single">
                  <div><div style="font-weight:800;font-size:12px;">👆 Single Tap (1×)</div><div class="meta" style="font-size:11.5px;">Instant press</div></div>
                  <button type="button" class="gest-test-btn" data-test-tap="single">▶ Test</button>
                </div>
                <div class="gest-card pill" data-tap="double">
                  <div><div style="font-weight:800;font-size:12px;">✌️ Double Tap (2×)</div><div class="meta" style="font-size:11.5px;">Quick 2-press</div></div>
                  <button type="button" class="gest-test-btn" data-test-tap="double">▶ Test</button>
                </div>
                <div class="gest-card pill" data-tap="triple">
                  <div><div style="font-weight:800;font-size:12px;">🤟 Triple Tap (3×)</div><div class="meta" style="font-size:11.5px;">3-press scene</div></div>
                  <button type="button" class="gest-test-btn" data-test-tap="triple">▶ Test</button>
                </div>
                <div class="gest-card pill" data-tap="long">
                  <div><div style="font-weight:800;font-size:12px;">⏱️ Long Hold</div><div class="meta" style="font-size:11.5px;">Hold ~0.7s</div></div>
                  <button type="button" class="gest-test-btn" data-test-tap="long">▶ Test</button>
                </div>
              </div>

              <div id="haVirtualOnlyGateBanner" style="display:none;margin:6px 0 10px;padding:8px 11px;border-radius:9px;background:#fdf4ff;border:1.5px solid #1e40af;color:#1e3a8a;font-size:11.5px;font-weight:700;line-height:1.38">
                🟣 <b>Virtual-Only Remote Gesture Selected:</b> Physical 2.4 GHz MiBoxer panels only support <b>Single Tap</b> &amp; <b>Analog Sliders</b>. Saving Double/Triple/Long-Hold automatically color-codes and restricts this custom remote to <b>Web / Phone QR Virtual Remote</b> mode!
              </div>
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px">
                <label style="margin:0">Step B — Target Smart Home Device &amp; Guided Control</label>
                <button type="button" id="haOpenCrystalMapperBtn" style="background:linear-gradient(135deg,#0369a1,#2563eb);color:#fff;border:0;border-radius:8px;padding:6px 12px;font-size:11.5px;font-weight:800;cursor:pointer;box-shadow:0 3px 10px rgba(2,132,199,0.25)">
                  💎 Open Crystal-Tile Device &amp; Control Picker
                </button>
              </div>
              <div class="dom-chips" id="haDomChips">
                <span class="dom-chip active" data-dom="all">All</span>
                <span class="dom-chip" data-dom="light">💡 Lights</span>
                <span class="dom-chip" data-dom="fan">🌀 Fans</span>
                <span class="dom-chip" data-dom="climate">❄️ Climate</span>
                <span class="dom-chip" data-dom="cover">🪟 Covers</span>
                <span class="dom-chip" data-dom="switch">🔌 Switches</span>
                <span class="dom-chip" data-dom="scene">🎬 Scenes</span>
              </div>
              <div style="display:flex;gap:8px;align-items:center;">
                <select id="mapEntity" style="flex:1;"></select>
                <button id="runEntityBtn" class="sec" type="button" style="white-space:nowrap;">▶ Test Device</button>
              </div>
              <div class="act-tiles" id="haActTiles">
                <div class="act-tile active" data-svc="homeassistant.toggle">🔄 Toggle</div>
                <div class="act-tile" data-svc="homeassistant.turn_on">🟢 Turn ON</div>
                <div class="act-tile" data-svc="homeassistant.turn_off">⚫ Turn OFF</div>
                <div class="act-tile" data-svc="cover.open_cover">⬆️ Open</div>
                <div class="act-tile" data-svc="cover.close_cover">⬇️ Close</div>
              </div>
              <select id="mapService" style="display:none;"><option value="homeassistant.toggle">Toggle</option><option value="homeassistant.turn_on">Turn On</option><option value="homeassistant.turn_off">Turn Off</option><option value="cover.open_cover">Open Cover</option><option value="cover.close_cover">Close Cover</option></select>

              <div style="margin-top:12px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                <input id="autoAlias" type="text" placeholder="Optional automation label (auto-named if blank)" style="flex:1;min-width:180px;" />
                <button id="saveAutoBtn" type="button" style="background:#16a34a;border-color:#15803d;color:#fff;padding:8px 16px;">✨ Save Mapping to HA</button>
              </div>
              <div id="savedBindList" class="saved-bind-list"></div>
            </div>

            <!-- TAB 2: Hardware Pairing & Physical Finger Calibration -->
            <div class="insp-pane" data-ipane="link" style="display:none;">
              <h4 style="margin:0 0 6px;font-size:14px;">🔗 Two-Way Physical Panel &amp; Custom Stencil Pairing</h4>
              <p class="meta" style="margin:0 0 10px;">Pair a custom stencil exclusively with its matching base hardware shell so physical 2.4 GHz touches animate your custom stencil &amp; peel-back view.</p>
              <div id="haLinkBar" style="margin-bottom:14px;"></div>
              <hr style="border:0;border-top:1px solid var(--divider-color);margin:14px 0;" />
              <h4 style="margin:0 0 6px;font-size:14px;">🎯 Physical Capacitive Wheel &amp; Slider Calibration</h4>
              <p class="meta" style="margin:0 0 8px;">Align your physical MiBoxer glass touch ring (12 o'clock &amp; 3 o'clock) and slider endpoints 1:1 with the visual reticle.</p>
              <div id="calBanner"></div>
            </div>

            <!-- TAB 3: Stencil Labels, Accessibility & 1:1 Print / POD Export -->
            <div class="insp-pane" data-ipane="pod" style="display:none;">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
                <div>
                  <h4 style="margin:0;font-size:14px;">🖨️ Stencil Designer &amp; 1:1 Millimeter Print / POD</h4>
                  <div class="meta">Design full custom stencils or export calibrated 1:1 vector decals.</div>
                </div>
                <button id="openHubStencilStudioBtn2" type="button" style="background:#0f172a;color:#fff;">🎨 Launch Fullscreen Stencil Studio</button>
              </div>
              <div class="field-grid">
                <div>
                  <label>Overlay &amp; Accessibility Theme</label>
                  <select id="overlayThemeSel">
                    <option value="standard">Standard Overlay</option>
                    <option value="high_contrast">High-Contrast Labels</option>
                    <option value="accessibility">Large-Print / Accessibility</option>
                  </select>
                </div>
                <div>
                  <label>Print / Sticker Material</label>
                  <select id="podMaterialSel">
                    <option value="peelable_matte_vinyl">Peelable / Repositionable Matte Vinyl</option>
                    <option value="permanent_matte_vinyl">Permanent Matte Vinyl</option>
                    <option value="laminated_pet">Laminated PET Decal</option>
                    <option value="die_cut_stencil">Die-Cut Stencil</option>
                  </select>
                </div>
                <div>
                  <label>Quick Badge Target</label>
                  <select id="posTargetSel"></select>
                </div>
                <div>
                  <label>Quick Badge Icon &amp; Text</label>
                  <div style="display:flex;gap:5px;">
                    <select id="customIconSel" style="width:90px;">
                      <option value="">None</option>
                      <option value="💡">💡</option><option value="🪟">🪟</option><option value="🌡️">🌡️</option>
                      <option value="🌀">🌀</option><option value="🎬">🎬</option><option value="🌙">🌙</option>
                      <option value="☀️">☀️</option><option value="⚡">⚡</option><option value="🔒">🔒</option>
                    </select>
                    <input id="customLabelInp" type="text" placeholder="Label" />
                    <button id="applyLabelBtn" class="sec" type="button">Set</button>
                  </div>
                </div>
              </div>
              <div id="podSpecsLine" class="meta" style="margin:10px 0;padding:8px 10px;border-radius:8px;background:var(--secondary-background-color);font-weight:700;"></div>
              <div class="pills">
                <button id="dlSvg1to1Btn" type="button">⬇ Download 1:1 SVG</button>
                <button id="dlStencilSvgBtn" class="sec" type="button">⬇ Download 1:1 Stencil Cut SVG</button>
                <button id="openPrintSheetBtn" class="sec" type="button">🖨️ Print Sheet (10mm Ruler)</button>
                <button id="dlPodJsonBtn" class="sec" type="button">📦 Download POD JSON</button>
                <button id="copyPodJsonBtn" class="sec" type="button">📋 Copy POD JSON</button>
              </div>
            </div>

            <!-- TAB 4: Optional Generated YAML -->
            <div class="insp-pane" data-ipane="yaml" style="display:none;">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px;">
                <div class="meta">Optional Home Assistant Automation YAML (updates live from Tab 1):</div>
                <div class="pills">
                  <button id="copyYamlBtn" class="sec" type="button">📋 Copy YAML</button>
                  <button id="testVirtualBtn" class="sec" type="button">📡 Fire Virtual Event</button>
                </div>
              </div>
              <pre id="yamlPreview"></pre>
            </div>
          </div>
        </div>
      </div>`;

    try { window.name = "milight_ha_studio_parent"; } catch (_) {}
        const switchHaInspTab = (tabName) => {
      this._activeInspTab = tabName;
      this.querySelectorAll("#haInspTabs .insp-tab").forEach((b) => b.classList.toggle("active", b.dataset.itab === tabName));
      this.querySelectorAll(".insp-pane[data-ipane]").forEach((p) => { p.style.display = p.dataset.ipane === tabName ? "block" : "none"; });
    };
    this._switchInspTab = switchHaInspTab;
    this.querySelectorAll("#haInspTabs .insp-tab").forEach((b) => {
      b.onclick = () => switchHaInspTab(b.dataset.itab);
    });
    const openSampleLabNow = () => {
      if (window.MiLightRemoteStudio && window.MiLightRemoteStudio.openSampleRemotesBrowser) {
        window.MiLightRemoteStudio.openSampleRemotesBrowser({
          hexId: this._selHex,
          hubUrl: this._getHubUrl(),
          onSaveCustomModel: async () => { await this._loadRemotes(); this._refreshStudioView(); }
        });
      }
    };
    const scTopBtn = this.querySelector("#openSampleCatalogTopBtn");
    if (scTopBtn) scTopBtn.onclick = openSampleLabNow;
    const scSideBtn = this.querySelector("#openSampleLabSideBtn");
    if (scSideBtn) scSideBtn.onclick = openSampleLabNow;
    this.querySelectorAll("#remFilterTabs [data-rfilt]").forEach((fb) => {
      fb.onclick = () => {
        this._remSidebarFilter = fb.getAttribute("data-rfilt") || "all";
        this.querySelectorAll("#remFilterTabs [data-rfilt]").forEach((x) => x.classList.toggle("active", x === fb));
        this._refreshStudioView();
      };
    });
    const stBtn2 = this.querySelector("#openHubStencilStudioBtn2");
    if (stBtn2) stBtn2.onclick = () => this.querySelector("#openHubStencilStudioBtn")?.click();
    const stBtn = this.querySelector("#openHubStencilStudioBtn");
    if (stBtn) stBtn.onclick = () => {
      const r = (this._remotes || []).find((x) => String(x.hex || "").toUpperCase() === String(this._selHex || "").toUpperCase()) || this._remotes[0] || {};
      const mod = this._resolveModel(r);
      if (!window.MiLightRemoteStudio) { alert("Hub Remote Studio script not loaded yet."); return; }
      window.MiLightRemoteStudio.openFaciaDesigner({
          platform: "ha",
          fetchSmartTargets: () => this._hass.callApi("GET", "milight_remote_studio/smart_targets").then(r => r.devices || []),
          foldExternalDevices: (body) => this._hass.callApi("POST", "milight_remote_studio/fold_external_devices", body),
          onTestSmartRule: (sel) => this._hass.callApi("POST", "milight_remote_studio/smart_rules", {
            op: "test",
            rule: { id: "test_live", entity_id: sel.entity_id, ruleSpec: sel }
          }),
          onSaveSmartRule: async (sel, ctx) => {
            await this._hass.callApi("POST", "milight_remote_studio/smart_rules", {
              op: "upsert",
              rule: {
                replaceSlot: true,
                enabled: true,
                remoteHex: ctx.hexId,
                zone: ctx.activeZone ?? 1,
                control: ctx.slotKey || "on",
                gesture: sel.gesture || "single",
                virtualOnly: Boolean(sel.virtualOnly),
                entity_id: sel.entity_id,
                name: ctx.hexId + ' Z' + (ctx.activeZone ?? 1) + ' [' + ctx.slotKey + '] -> ' + sel.deviceName + ' (' + sel.summary + ')',
                ruleSpec: sel
              }
            });
          },
        hubUrl: this._getHubUrl(),
        model: mod,
        hexId: this._selHex,
        linkedHexId: r.linked_hex_id || '',
        remoteName: r.name || this._selHex,
        facia: r.facia || (mod && mod.facia),
        touchZones: r.touch_zones || (mod && mod.touchZones),
        onTestAction: (act, val, z) => {
          this._triggerVisualFeedback(this._selHex, act, z, "ui", val);
          this._throttledSend(this._selHex, z, act, val);
        },
        onSaveCustomModel: async () => { await this._loadRemotes(); this._refreshStudioView(); },
        onDeleteCustomModel: async () => { await this._loadRemotes(); this._refreshStudioView(); }
      });
    };
    this.querySelector("#openTwinBtn").onclick = () => {
      const retUrl = encodeURIComponent(window.location.href);
      const sep = twinUrl.includes("?") ? "&" : "?";
      const fullTwinUrl = `${twinUrl}${sep}ret=${retUrl}&src=ha&hex=${encodeURIComponent(String(this._selHex || "").toUpperCase())}`;
      if (this._twinWin && !this._twinWin.closed) {
        this._twinWin.location.href = fullTwinUrl;
        this._twinWin.focus();
      } else {
        this._twinWin = window.open(fullTwinUrl, "milight_3d_twin_singleton");
      }
    };
    this.querySelector("#liveSendChk").onchange = (e) => { this._liveSend = e.target.checked; };
    this.querySelector("#refreshBtn").onclick = async (ev) => {
        const btn = ev && ev.currentTarget ? ev.currentTarget : (this.shadowRoot || this).querySelector('#refreshBtn');
        const origHtml = btn ? btn.innerHTML : '🔄 Sync Remotes';
        if (btn) { btn.disabled = true; btn.style.opacity = '0.85'; btn.innerHTML = '⏳ Syncing Hub…'; }
        try {
          await (this._loadRemotes());
          const cnt = Array.isArray(this._remotes) ? this._remotes.length : (this._remotes ? Object.keys(this._remotes).length : 0);
          if (btn) {
            btn.disabled = false; btn.style.opacity = '1';
            btn.classList.add('mrs-sync-flash-ok');
            btn.innerHTML = `✅ Synced (${cnt})!`;
            setTimeout(() => { if (btn.isConnected) { btn.classList.remove('mrs-sync-flash-ok'); btn.innerHTML = origHtml; } }, 2400);
          }
        } catch (err) {
          if (btn) {
            btn.disabled = false; btn.style.opacity = '1';
            btn.classList.add('mrs-sync-flash-warn');
            btn.innerHTML = '⚠️ Hub Offline';
            setTimeout(() => { if (btn.isConnected) { btn.classList.remove('mrs-sync-flash-warn'); btn.innerHTML = origHtml; } }, 3000);
          }
        }
      };
    window.__MLRS_STAGE_DOWNLOAD = async (filename, content, mime) => {
      if (!this._hass) return null;
      const res = await this._hass.callApi("POST", "milight_remote_studio/download_stage", { filename, content, mime });
      return res && res.url ? res.url : null;
    };

    
      const wfBox = (this.shadowRoot || this).querySelector('#mrsWorkflowLauncherMount');
      if (wfBox && window.MiLightRemoteStudio && window.MiLightRemoteStudio.mountWorkflowLauncher) {
        window.MiLightRemoteStudio.mountWorkflowLauncher(wfBox, {
          launcherId: 'ha_main_studio',
          onOpenRecommender: () => {
            const hObj = this._hass || this.hass || {};
            const statesMap = hObj.states || {};
            const allowedDoms = new Set(['light', 'cover', 'fan', 'climate', 'media_player', 'switch', 'scene', 'script']);
            const haDevs = Object.entries(statesMap)
              .filter(([eid]) => allowedDoms.has(eid.split('.')[0]))
              .map(([eid, st]) => ({
                entity_id: eid,
                domain: eid.split('.')[0],
                name: (st && st.attributes && st.attributes.friendly_name) || eid,
                dimmable: eid.startsWith('light.') ? Boolean(!st.attributes || !st.attributes.supported_color_modes || !st.attributes.supported_color_modes.every(m => m === 'onoff')) : true
              }));
            if (window.MiLightRemoteStudio && window.MiLightRemoteStudio.openDeviceRecommenderWizard) {
              window.MiLightRemoteStudio.openDeviceRecommenderWizard({
                devices: haDevs,
                hexId: this._selectedHex || '',
                hubUrl: this._hubUrl || '',
                onSaveCustomModel: async (res) => {
                  if (res && res.customModel && window.MiBoxerCatalog && window.MiBoxerCatalog.upsertCustomModel) {
                    window.MiBoxerCatalog.upsertCustomModel(res.customModel);
                  }
                  if (typeof this._saveCustomModelToBackend === 'function') {
                    try { await this._saveCustomModelToBackend(res); } catch (_) {}
                  }
                  if (typeof this._render === 'function') this._render();
                }
              });
            }
          },
          onOpenStencil: (wfMode) => {
            this._pendingStencilWorkflow = wfMode;
            const sb = (this.shadowRoot || this).querySelector('#openHubStencilStudioBtn');
            if (sb) sb.click();
          },
          onFocusMapper: () => {
            const mapperCol = (this.shadowRoot || this).querySelector('.col-right, [data-tab="mapper"], #mapperPane') || (this.shadowRoot || this).querySelectorAll('.card, section')[2];
            if (mapperCol) {
              mapperCol.classList.add('mlrs-tour-focus');
              mapperCol.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
              setTimeout(() => mapperCol.classList.remove('mlrs-tour-focus'), 3600);
            }
          },
          onStartShowcase: () => {
            localStorage.setItem('mlrs_tour_ha_studio_hide', '0');
            localStorage.setItem('mlrs_tour_ha_studio_idx', '0');
            localStorage.setItem('mlrs_tour_main_studio_hide', '0');
            if (typeof this._render === 'function') this._render();
            else location.reload();
          },
          onSyncAndCalibrate: () => {
            const sy = (this.shadowRoot || this).querySelector('#refreshBtn');
            if (sy) sy.click();
          }
        });
      }

      const tourMount = this.querySelector("#haGuidedTourBar");
    if (tourMount && window.MiLightRemoteStudio && window.MiLightRemoteStudio.mountShowcaseTour) {
      window.MiLightRemoteStudio.mountShowcaseTour(tourMount, {
        tourId: "ha_studio_main",
        steps: [
          { title: "Live 2.4 GHz RF vs Virtual Screen Reticles", body: "Physical MiBoxer wall-panel touches glow Green (RF) while screen clicks/drags glow Amber (UI) with 1:1 finger tracking.", actionLabel: "Pulse Live Demo", onAction: (_arg0, _arg1, _arg2, _arg3, meta) => {
          const _isHold = Boolean(meta && meta.gesture === 'long_hold');
          if (_isHold) {
            this._selectedGesture = 'long_hold';
            this._lastHoldTs = Date.now();
            try { __mlrsSyncMainPanelHoldUi(this, _arg0, _arg1, _arg2, _arg3, meta); } catch (_) {}
          } else if (meta && meta.gesture === 'single_tap') {
            if (this._selectedGesture === 'long_hold' && (!this._lastHoldTs || Date.now() - this._lastHoldTs > 1200)) {
              if (!this._lastHoldTs || Date.now() - this._lastHoldTs > 900) this._selectedGesture = 'single_tap';
            }
          } const a = this._computedAction(); this._triggerVisualFeedback(this._selHex, a, this._selZone, "ui"); } },
          { title: "Real-World Peel-Back Custom Stencils", body: "Select 0x3DB8 (3D Estate B8) and peel back the custom vinyl decal to inspect the bare factory B8 glass panel paired underneath.", actionLabel: "Peel Back 0x3DB8 (55%)", onAction: (_arg0, _arg1, _arg2, _arg3, meta) => {
          const _isHold = Boolean(meta && meta.gesture === 'long_hold');
          if (_isHold) {
            this._selectedGesture = 'long_hold';
            this._lastHoldTs = Date.now();
            try { __mlrsSyncMainPanelHoldUi(this, _arg0, _arg1, _arg2, _arg3, meta); } catch (_) {}
          } else if (meta && meta.gesture === 'single_tap') {
            if (this._selectedGesture === 'long_hold' && (!this._lastHoldTs || Date.now() - this._lastHoldTs > 1200)) {
              if (!this._lastHoldTs || Date.now() - this._lastHoldTs > 900) this._selectedGesture = 'single_tap';
            }
          } const r = (this._remotes||[]).find(x=>String(x.hex).toUpperCase()==="0X3DB8"); if (r) { this._selHex = r.hex; this._peelPct = 55; this._refreshStudioView(); } } },
          { title: "Visual Button & Gesture Mapper (Zero YAML Required)", body: "Click any pad or wheel slice on the remote, test 1x / 2x / 3x / Hold gestures with the ▶ Test buttons, and save directly to HA Automations.", actionLabel: "Test 2x Double Tap", onAction: (_arg0, _arg1, _arg2, _arg3, meta) => {
          const _isHold = Boolean(meta && meta.gesture === 'long_hold');
          if (_isHold) {
            this._selectedGesture = 'long_hold';
            this._lastHoldTs = Date.now();
            try { __mlrsSyncMainPanelHoldUi(this, _arg0, _arg1, _arg2, _arg3, meta); } catch (_) {}
          } else if (meta && meta.gesture === 'single_tap') {
            if (this._selectedGesture === 'long_hold' && (!this._lastHoldTs || Date.now() - this._lastHoldTs > 1200)) {
              if (!this._lastHoldTs || Date.now() - this._lastHoldTs > 900) this._selectedGesture = 'single_tap';
            }
          } const b = this.querySelector('[data-test-tap="double"]'); if (b) b.click(); } },
          { title: "Physical Finger Position Calibration", body: "Use Calibrate Wheel + Sliders under any physical remote so raw MiBoxer capacitive angles align 1:1 with screen clock degrees.", actionLabel: "Highlight Calibration", onAction: (_arg0, _arg1, _arg2, _arg3, meta) => {
          const _isHold = Boolean(meta && meta.gesture === 'long_hold');
          if (_isHold) {
            this._selectedGesture = 'long_hold';
            this._lastHoldTs = Date.now();
            try { __mlrsSyncMainPanelHoldUi(this, _arg0, _arg1, _arg2, _arg3, meta); } catch (_) {}
          } else if (meta && meta.gesture === 'single_tap') {
            if (this._selectedGesture === 'long_hold' && (!this._lastHoldTs || Date.now() - this._lastHoldTs > 1200)) {
              if (!this._lastHoldTs || Date.now() - this._lastHoldTs > 900) this._selectedGesture = 'single_tap';
            }
          } if (this._switchInspTab) this._switchInspTab("link"); } },
          { title: "Fullscreen Capacitive Stencil Studio", body: "Design custom multi-zone room icons, mask unused buttons, and configure Step-Cycle (1 to 6) + Long-Hold pads.", actionLabel: "Open Stencil Studio", onAction: (_arg0, _arg1, _arg2, _arg3, meta) => {
          const _isHold = Boolean(meta && meta.gesture === 'long_hold');
          if (_isHold) {
            this._selectedGesture = 'long_hold';
            this._lastHoldTs = Date.now();
            try { __mlrsSyncMainPanelHoldUi(this, _arg0, _arg1, _arg2, _arg3, meta); } catch (_) {}
          } else if (meta && meta.gesture === 'single_tap') {
            if (this._selectedGesture === 'long_hold' && (!this._lastHoldTs || Date.now() - this._lastHoldTs > 1200)) {
              if (!this._lastHoldTs || Date.now() - this._lastHoldTs > 900) this._selectedGesture = 'single_tap';
            }
          } this.querySelector("#openHubStencilStudioBtn")?.click(); } },
          { title: "1:1 Millimeter SVG, 10 mm Ruler Print & POD JSON", body: "Export true-scale 1:1 vector stencils (extension-safe download) or print sheets with a 10 mm verification box.", actionLabel: "Download 1:1 SVG", onAction: (_arg0, _arg1, _arg2, _arg3, meta) => {
          const _isHold = Boolean(meta && meta.gesture === 'long_hold');
          if (_isHold) {
            this._selectedGesture = 'long_hold';
            this._lastHoldTs = Date.now();
            try { __mlrsSyncMainPanelHoldUi(this, _arg0, _arg1, _arg2, _arg3, meta); } catch (_) {}
          } else if (meta && meta.gesture === 'single_tap') {
            if (this._selectedGesture === 'long_hold' && (!this._lastHoldTs || Date.now() - this._lastHoldTs > 1200)) {
              if (!this._lastHoldTs || Date.now() - this._lastHoldTs > 900) this._selectedGesture = 'single_tap';
            }
          } if (this._switchInspTab) this._switchInspTab("pod"); this.querySelector("#dlSvg1to1Btn")?.click(); } }
        ]
      });
    }

    this.querySelectorAll("#haMapperTabs .mapper-tab").forEach((tb) => {
      tb.onclick = () => {
        const isVis = tb.dataset.mtab === "visual";
        this.querySelectorAll("#haMapperTabs .mapper-tab").forEach((x) => x.classList.toggle("active", x === tb));
        const vp = this.querySelector("#haVisualMapperPane"), yp = this.querySelector("#haYamlMapperPane");
        if (vp) vp.style.display = isVis ? "block" : "none";
        if (yp) yp.style.display = isVis ? "none" : "block";
      };
    });

    this.querySelectorAll("#tapPills .pill").forEach((b) => {
      b.onclick = () => {
        this._tapMod = b.dataset.tap;
        this.querySelectorAll("#tapPills .pill").forEach((x) => x.classList.toggle("active", x === b));
        this._refreshStudioView();
      };
    });

    this.querySelectorAll("[data-test-tap]").forEach((tb) => {
      tb.onclick = (ev) => {
        ev.stopPropagation();
        const tapKind = tb.getAttribute("data-test-tap") || "single";
        this._tapMod = tapKind;
        this.querySelectorAll("#tapPills .pill").forEach((x) => x.classList.toggle("active", x.dataset.tap === tapKind));
        const action = this._computedAction();
        this._triggerVisualFeedback(this._selHex, action, this._selZone, "ui");
        this._throttledSend(this._selHex, this._selZone, action);
        this._updateYaml();
      };
    });

    this.querySelectorAll("#haDomChips .dom-chip").forEach((ch) => {
      ch.onclick = () => {
        this._entityDomainFilter = ch.dataset.dom || "all";
        this.querySelectorAll("#haDomChips .dom-chip").forEach((x) => x.classList.toggle("active", x === ch));
        this._populateEntities();
      };
    });

    this.querySelectorAll("#haActTiles .act-tile").forEach((at) => {
      at.onclick = () => {
        const svc = at.dataset.svc || "homeassistant.toggle";
        const sel = this.querySelector("#mapService");
        if (sel) sel.value = svc;
        this.querySelectorAll("#haActTiles .act-tile").forEach((x) => x.classList.toggle("active", x === at));
        this._updateYaml();
      };
    });
    ["#mapEntity", "#mapService", "#autoAlias"].forEach((s) => {
      this.querySelector(s).onchange = () => this._updateYaml();
    });
    this.querySelector("#testVirtualBtn").onclick = () => {
      const action = this._computedAction();
      this._triggerVisualFeedback(this._selHex, action, this._selZone, "ui");
      this._throttledSend(this._selHex, this._selZone, action);
    };
        const updateVirtGateBanner = () => {
      const b = this.querySelector("#haVirtualOnlyGateBanner");
      if (b) b.style.display = (this._tap && this._tap !== "single") ? "block" : "none";
    };
    this.querySelectorAll("#tapPills .gest-card").forEach((gc) => {
      gc.addEventListener("click", () => setTimeout(updateVirtGateBanner, 10));
    });
    updateVirtGateBanner();

    const crysBtn = this.querySelector("#haOpenCrystalMapperBtn");
    if (crysBtn) {
      crysBtn.onclick = () => {
        if (!window.MiLightRemoteStudio || !window.MiLightRemoteStudio.openSmartDeviceCrystalPicker) return;
        const isSliderAct = ["hue", "brightness", "kelvin", "color_temp", "saturation"].includes(String(this._baseAct || ""));
        window.MiLightRemoteStudio.openSmartDeviceCrystalPicker({
          platform: "ha",
          slotKey: this._baseAct || "on",
          slotLabel: (this.querySelector("#visCtrlTitle")?.textContent || this._baseAct || "Zone 1 \u00B7 ON"),
          supportsSlider: isSliderAct,
          currentBind: { gesture: this._tap || "single" },
          fetchTargets: () => this._hass.callApi("GET", "milight_remote_studio/smart_targets").then((r) => r.devices || []),
          foldExternalDevices: (body) => this._hass.callApi("POST", "milight_remote_studio/fold_external_devices", body),
          onTestRule: (sel) => this._hass.callApi("POST", "milight_remote_studio/smart_rules", {
            op: "test",
            rule: { id: "preview_test", entity_id: sel.entity_id, ruleSpec: sel }
          }),
          onApply: async (sel) => {
            const ruleObj = {
              replaceSlot: true,
              enabled: true,
              remoteHex: this._selHex,
              zone: this._selZone,
              control: this._baseAct || "on",
              gesture: sel.gesture || "single",
              virtualOnly: Boolean(sel.virtualOnly),
              entity_id: sel.entity_id,
              name: this._selHex + ' Z' + this._selZone + ' [' + (this._baseAct || 'on') + ' \u00B7 ' + sel.gesture + '] -> ' + sel.deviceName + ' (' + sel.summary + ')',
              ruleSpec: sel
            };
            await this._hass.callApi("POST", "milight_remote_studio/smart_rules", { op: "upsert", rule: ruleObj });
            const curRem = (this._remotes || []).find((x) => String(x.hex || "").toUpperCase() === String(this._selHex || "").toUpperCase());
            const nextFacia = Object.assign({}, (curRem && curRem.facia) || { enabled: true, pads: {} }, {
              managed_by: "smarthome",
              managed_platform: "ha",
              has_non_milight_bindings: true,
              virtual_only: Boolean(sel.virtualOnly || (curRem && curRem.facia && curRem.facia.virtual_only))
            });
            if (curRem) {
              curRem.facia = nextFacia;
              if (nextFacia.virtual_only) curRem.virtual_only = true;
            }
            await this._hass.callApi("POST", "milight_remote_studio/studio_meta", {
              hex_id: this._selHex,
              facia: nextFacia,
              managed_by: "smarthome"
            }).catch(() => {});

            this._savedSessionBinds = (this._savedSessionBinds || []).concat([{
              hex: this._selHex, zone: this._selZone, action: (this._baseAct || 'on') + ' (' + sel.gesture + ')',
              entity_id: sel.entity_id, service: sel.behaviorMode, alias: sel.summary, virtualOnly: sel.virtualOnly
            }]);
            const sbBox = this.querySelector("#savedBindList");
            if (sbBox) {
              sbBox.innerHTML = this._savedSessionBinds.slice(-5).reverse().map((b) =>
                '<div class="saved-bind-item" style="' + (b.virtualOnly ? 'border-left:3px solid #1e40af;background:#fdf4ff' : '') + '"><span>' + (b.virtualOnly ? '\u{1F7E3} [VIRTUAL ONLY]' : '\u2705') + ' <b>' + b.hex + ' Z' + b.zone + ' \u00B7 ' + b.action + '</b> &rarr; <code>' + b.entity_id + '</code> (' + b.alias + ')</span></div>'
              ).join("");
              if (window.MLRS_I18N && window.MLRS_I18N.apply) window.MLRS_I18N.apply(sbBox);
            }
            const stEl = this.querySelector("#status");
            if (stEl) {
              const rawMsg = (sel.virtualOnly ? '\u{1F7E3} Saved Virtual-Only Rule: ' : '\u2705 Saved Smart Home Rule: ') + sel.deviceName + ' \u2014 ' + sel.summary;
              stEl.textContent = (window.MLRS_I18N && window.MLRS_I18N.t) ? window.MLRS_I18N.t(rawMsg) : rawMsg;
            }
            if (typeof this._renderRemotesList === "function") this._renderRemotesList();
            if (typeof this._refreshStudioView === "function") this._refreshStudioView();
          }
        });
      };
    }
    this.querySelector("#runEntityBtn").onclick = async () => {
      const entity_id = this.querySelector("#mapEntity").value;
      const [d, s] = (this.querySelector("#mapService").value || "homeassistant.toggle").split(".");
      if (this._hass && entity_id) {
        await this._hass.callService(d, s, { entity_id });
        this.querySelector("#status").textContent = `Tested ${d}.${s} on ${entity_id}`;
      }
    };
    this.querySelector("#saveAutoBtn").onclick = async () => {
      const entity_id = this.querySelector("#mapEntity").value;
      const service = this.querySelector("#mapService").value;
      const action = this._computedAction();
      const label = this.querySelector("#autoAlias").value.trim() || undefined;
      if (!this._hass || !entity_id) return;
      try {
        const isWholeZone = (action === "whole_zone_light");
        const res = await this._hass.callApi("POST", "milight_remote_studio/create_automation", {
          hex: this._selHex, zone: this._selZone, action, entity_id, service, label
        });
        this.querySelector("#status").textContent = `Saved & reloaded HA Automation: "${res.alias}"!`;
this._savedSessionBinds = (this._savedSessionBinds || []).concat([{ hex: this._selHex, zone: this._selZone, action, entity_id, service, alias: res.alias }]);
        // If bound HA entity is NOT a MiBoxer zone light, automatically stamp remote's facia/studio_meta as `managed_by: "smarthome"` so Hub locks it Read-Only!
        try {
          const eidLower = String(entity_id || "").trim().toLowerCase();
          const eidDom = eidLower.split(".")[0];
          const stObj = this._hass && this._hass.states ? this._hass.states[entity_id] : null;
          const isMiLightEntity = eidDom === "light" && (
            /milight|miboxer/.test(eidLower) ||
            (stObj && stObj.attributes && /milight|miboxer/i.test(JSON.stringify(stObj.attributes)))
          );
          if (!isMiLightEntity) {
            const curRem = (this._remotes || []).find((x) => String(x.hex || "").toUpperCase() === String(this._selHex || "").toUpperCase());
            const nextFacia = Object.assign({}, (curRem && curRem.facia) || { enabled: true, pads: {} }, {
              managed_by: "smarthome",
              managed_platform: "ha",
              has_non_milight_bindings: true
            });
            if (curRem) curRem.facia = nextFacia;
            const metaPayload = { hex_id: this._selHex, facia: nextFacia, managed_by: "smarthome" };
            if (curRem && curRem.device_id) metaPayload.device_id = curRem.device_id;
            await this._hass.callApi("POST", "milight_remote_studio/studio_meta", metaPayload).catch(() => {});
            const hubUrl = this._getHubUrl();
            if (hubUrl) {
              fetch(`${hubUrl}/api/remotes/studio_meta`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(metaPayload)
              }).catch(() => {});
            }
          }
        } catch (_) {}
        const sbBox = this.querySelector("#savedBindList");
        if (sbBox) {
          sbBox.innerHTML = this._savedSessionBinds.slice(-4).reverse().map((b) => `<div class="saved-bind-item"><span>✅ <b>${b.hex} Z${b.zone} · ${b.action}</b> &rarr; <code>${b.entity_id}</code> (${b.service.split('.')[1]})</span></div>`).join("");
        }
      } catch (e) {
        this.querySelector("#status").textContent = `Save failed: ${e.message}`;
      }
    };
    this.querySelector("#copyYamlBtn").onclick = async () => {
      const txt = this.querySelector("#yamlPreview").textContent || "";
      if (navigator.clipboard && txt) {
        await navigator.clipboard.writeText(txt);
        this.querySelector("#status").textContent = "Copied automation YAML!";
      }
    };
    this.querySelector("#overlayThemeSel").onchange = (e) => {
      this._overlayTheme = e.target.value;
      this._refreshStudioView();
    };
    this.querySelector("#podMaterialSel").onchange = (e) => {
      this._podMaterial = e.target.value;
      this._updateYaml();
    };
    this.querySelector("#posTargetSel").onchange = () => {
      this._syncTargetInputs();
    };
    this.querySelector("#customIconSel").onchange = () => {
      const k = this.querySelector("#posTargetSel").value || this._labelKey(this._baseAct, this._selZone);
      const ico = this.querySelector("#customIconSel").value;
      const iMap = this._iconMapForHex(this._selHex);
      if (ico) iMap[k] = ico;
      else delete iMap[k];
      this._refreshStudioView();
    };
    this.querySelector("#applyLabelBtn").onclick = () => {
      const k = this.querySelector("#posTargetSel").value || this._labelKey(this._baseAct, this._selZone);
      const val = (this.querySelector("#customLabelInp").value || "").trim();
      const ico = (this.querySelector("#customIconSel").value || "").trim();
      const lMap = this._labelMapForHex(this._selHex);
      const iMap = this._iconMapForHex(this._selHex);
      if (val) lMap[k] = val;
      else delete lMap[k];
      if (ico) iMap[k] = ico;
      else delete iMap[k];
      this._refreshStudioView();
    };
        this.querySelector("#dlStencilSvgBtn").onclick = () => {
  const rem = this._remotes.find((r) => String(r.hex || "").toUpperCase() === this._selHex.toUpperCase()) || this._remotes[0] || { hex: this._selHex, name: this._selHex };
  const mod = this._resolveModel(rem);
  this._downloadFile(`${mod.id.toLowerCase()}_${rem.hex.toLowerCase()}_stencil_1to1.svg`, this._buildStencilSvg(rem, mod), "image/svg+xml");
  this.querySelector("#status").textContent = `Downloaded 1:1 Stencil SVG for ${mod.id} (${rem.hex})`;
};
    this.querySelector("#dlSvg1to1Btn").onclick = () => {
      const rem = this._remotes.find((r) => String(r.hex || "").toUpperCase() === this._selHex.toUpperCase()) || this._remotes[0] || { hex: this._selHex, name: this._selHex };
      const mod = this._resolveModel(rem);
      this._downloadFile(`${mod.id.toLowerCase()}_${rem.hex.toLowerCase()}_1to1.svg`, this._buildOneToOneSvg(rem, mod), "image/svg+xml");
      this.querySelector("#status").textContent = `Downloaded 1:1 SVG for ${mod.id} (${rem.hex})`;
    };
    this.querySelector("#openPrintSheetBtn").onclick = () => {
      const rem = this._remotes.find((r) => String(r.hex || "").toUpperCase() === this._selHex.toUpperCase()) || this._remotes[0] || { hex: this._selHex, name: this._selHex };
      const mod = this._resolveModel(rem);
      const dims = window.MiBoxerCatalog.getPhysicalDims(mod);
      const svg1to1 = this._buildOneToOneSvg(rem, mod);
      const w = window.open("", "_blank");
      if (!w) return;
      w.document.write(`<!doctype html><html><head><title>1:1 Print Sheet - ${mod.id}</title><style>
        body{font-family:sans-serif;padding:20px;color:#111}
        .ruler{display:inline-flex;align-items:center;gap:8px;border:1px dashed #444;padding:8px 12px;margin-bottom:16px;font-size:12px}
        .sq10{width:10mm;height:10mm;border:1.5px solid #000;background:#f3f4f6}
        @media print{.noprint{display:none}}
      
  /* [MLRS_HA_MOBILE_TABLET_POLISH_V2] */
  .app-shell button.ha-ws-tab,
  .app-shell button.ha-act-chip,
  .app-shell button.mlrs-cg-btn,
  .app-shell button.ha-area-pill,
  .app-shell button.ha-ov-chip-btn {
    min-height: 36px !important;
    padding-top: 6px !important;
    padding-bottom: 6px !important;
    display: inline-flex !important;
    align-items: center !important;
    white-space: nowrap !important;
  }
  .app-shell button.ha-lang-btn {
    min-height: 32px !important;
    min-width: 38px !important;
    padding: 5px 10px !important;
    font-size: 11.5px !important;
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    white-space: nowrap !important;
  }
  .app-shell button.ha-mode-tag,
  .app-shell button.ha-night-chip {
    min-height: 30px !important;
    min-width: 38px !important;
    padding: 4px 8px !important;
    font-size:11.5px !important;
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
  }
  .app-shell button.ha-sw-dot {
    width: 30px !important;
    height: 30px !important;
    min-width: 30px !important;
    min-height: 30px !important;
    border-radius: 999px !important;
    border: 6px solid transparent !important;
    background-clip: padding-box !important;
    box-shadow: inset 0 0 0 1px rgba(15,23,42,0.25) !important;
  }
  .app-shell button.ha-tools-item {
    min-height: 38px !important;
    padding: 8px 12px !important;
  }
  .app-shell .ha-tools-menu {
    max-height: calc(100dvh - 84px) !important;
    overflow-y: auto !important;
    overscroll-behavior: contain !important;
  }
  /* Prevent #haToolsDropdown from bleeding off left edge or bottom of Phone Portrait/Landscape & Small Tablets! */
  @media (max-width: 1023px) {
    .app-shell .ha-tools-menu.open {
      position: fixed !important;
      left: 12px !important;
      right: 12px !important;
      top: 64px !important;
      width: auto !important;
      max-width: 440px !important;
      margin-left: auto !important;
      margin-right: auto !important;
      max-height: calc(100dvh - 76px) !important;
      overflow-y: auto !important;
      z-index: 99995 !important;
    }
    .app-shell .ha-ov-grid {
      grid-template-columns: 1fr !important;
      overflow: visible !important;
    }
  }
  /* 2-Column Hue Compact Zone Cards on Mobile Phones (<640px) inside HA Overview */
  @media (max-width: 639px) {
    .app-shell .ha-light-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
      gap: 8px !important;
    }
    .app-shell .ha-micro-swatches { display: none !important; }
  }

</style></head><body>
        <div class="noprint"><button onclick="window.print()">Print / Save PDF (Set Scale = 100%)</button></div>
        <h2>${rem.name || mod.name} (${rem.hex}) — ${dims.width_mm} × ${dims.height_mm} mm (1:1 Scale)</h2>
        <div class="ruler"><div class="sq10"></div><span>10 mm × 10 mm Scale Check Box (Measure with ruler before cutting)</span></div>
        <div>${svg1to1}</div>
      </body></html>`);
      w.document.close();
    };
    this.querySelector("#copyPodJsonBtn").onclick = async () => {
      const rem = this._remotes.find((r) => String(r.hex || "").toUpperCase() === this._selHex.toUpperCase()) || this._remotes[0] || { hex: this._selHex, name: this._selHex };
      const mod = this._resolveModel(rem);
      const payload = JSON.stringify(this._buildPodOrderPayload(rem, mod), null, 2);
      if (navigator.clipboard) {
        await navigator.clipboard.writeText(payload);
        this.querySelector("#status").textContent = `Copied POD Order JSON for ${mod.id} (${rem.hex})`;
      }
    };
    this.querySelector("#dlPodJsonBtn").onclick = () => {
      const rem = this._remotes.find((r) => String(r.hex || "").toUpperCase() === this._selHex.toUpperCase()) || this._remotes[0] || { hex: this._selHex, name: this._selHex };
      const mod = this._resolveModel(rem);
      this._downloadFile(`${mod.id.toLowerCase()}_${rem.hex.toLowerCase()}_pod_order.json`, JSON.stringify(this._buildPodOrderPayload(rem, mod), null, 2), "application/json");
      this.querySelector("#status").textContent = `Downloaded POD Order JSON for ${mod.id} (${rem.hex})`;
    };

    this._populateEntities();
    this._loadRemotes();
  }

  _populateEntities() {
    if (!this._hass || !this._hass.states) return;
    const sel = this.querySelector("#mapEntity");
    if (!sel) return;
    const domF = this._entityDomainFilter || "all";
    const prevVal = sel.value;
    const ids = Object.keys(this._hass.states)
      .filter((id) => /^(light|fan|climate|cover|switch|scene|valve|input_boolean)\./.test(id))
      .filter((id) => domF === "all" || id.startsWith(domF + "."))
      .sort();
    sel.innerHTML = ids.map((id) => `<option value="${id}">${(this._hass.states[id].attributes.friendly_name || id)} (${id})</option>`).join("");
    if (prevVal && ids.includes(prevVal)) sel.value = prevVal;
    this._entitiesPopulated = true;
    this._updateYaml();
  }

  
  async _syncHaSmartWorkbench() {
    const host = this.querySelector("#haSmartWorkbenchHost");
    if (!host || !window.MiLightRemoteStudio || !MiLightRemoteStudio.mountSmartHomeWorkbench) return;
    if (!this._smartRulesLoaded && this._hass) {
      this._smartRulesLoaded = true;
      try {
        const res = await this._hass.callApi("GET", "milight_remote_studio/smart_targets");
        this._haSmartTargetsCache = res.devices || [];
        this._haSmartRules = res.rules || [];
      } catch (_) { this._haSmartRules = []; }
    }
    const self = this;
    if (!this._wbInstance) {
      this._wbInstance = MiLightRemoteStudio.mountSmartHomeWorkbench(host, {
        platform: "ha",
        getRemotes: () => self._remotes || [],
        getRules: () => self._haSmartRules || [],
        getInitialHex: () => self._selHex || window.__MLRS_INITIAL_REMOTE_HEX || "",
        onOpenRemoteDoctor: (rem) => {
          const fn = (window.MiLightRemoteStudio && window.MiLightRemoteStudio.openRemoteDoctorWizard) || window.openRemoteDoctorWizard;
          if (fn) fn({ platform: "ha", initialHex: rem && rem.hex });
        },
        getTopology: () => {
          const aliasCountByDev = {};
          const dash = self._hubDash || {};
          const gws = Array.isArray(dash.gateways) ? dash.gateways : [];
          const bulbZones = [];
          for (const g of gws) {
            const gd = g && g.device;
            if (!gd) continue;
            const did = Number(gd.device_id || 0), gid = Number(gd.group_id || 0);
            if (did > 0 && gid > 0) {
              aliasCountByDev[did] = (aliasCountByDev[did] || 0) + 1;
              const st = g.state || {};
              const isOn = String(st.status || st.state || "OFF").toUpperCase() === "ON";
              const level = st.level !== undefined ? Number(st.level) : (st.brightness !== undefined ? Math.round((Number(st.brightness) / 255) * 100) : null);
              bulbZones.push({ device_id: did, group_id: gid, alias: gd.alias || ("Zone " + gid), isOn, level });
            }
          }
          for (const a of (dash.aliases || [])) {
            const did = Number(a.device_id || 0);
            if (did > 0 && !bulbZones.some((z) => z.device_id === did)) aliasCountByDev[did] = (aliasCountByDev[did] || 0) + 1;
          }
          const bridges = [
            ...((dash.settings && Array.isArray(dash.settings.zone_bridges)) ? dash.settings.zone_bridges : []),
            ...((dash.settings && Array.isArray(dash.settings.remote_bridges)) ? dash.settings.remote_bridges : []),
            ...(Array.isArray(dash.remote_bridges) ? dash.remote_bridges : [])
          ];
          return { aliasCountByDev, bridges, bulbZones };
        },
        onSelectRemote: (r) => { if (r && r.hex) self._selHex = r.hex; },
        fetchTargets: async () => {
          const res = await self._hass.callApi("GET", "milight_remote_studio/smart_targets");
          self._haSmartTargetsCache = res.devices || [];
          self._haSmartRules = res.rules || self._haSmartRules || [];
          return self._haSmartTargetsCache;
        },
        foldExternalDevices: (body) => self._hass.callApi("POST", "milight_remote_studio/fold_external_devices", body),
        onTestRule: (sel) => self._hass.callApi("POST", "milight_remote_studio/smart_rules", { op: "test", rule: { id: "wb_test", entity_id: sel.entity_id, ruleSpec: sel } }),
        onSaveRule: async (rem, zone, slotKey, sel) => {
          const res = await self._hass.callApi("POST", "milight_remote_studio/smart_rules", {
            op: "upsert",
            rule: { replaceSlot: true, enabled: true, remoteHex: rem.hex, zone, control: slotKey, gesture: sel.gesture || "single", virtualOnly: Boolean(sel.virtualOnly), entity_id: sel.entity_id, name: rem.hex + " Z" + zone + " [" + slotKey + "] -> " + sel.deviceName + " (" + sel.summary + ")", ruleSpec: sel }
          });
          self._haSmartRules = res.rules || [];
          rem.facia = Object.assign({}, rem.facia || { enabled: true }, { pads: Object.assign({}, (rem.facia && rem.facia.pads) || {}) });
          rem.facia.pads[slotKey] = Object.assign({}, rem.facia.pads[slotKey] || {}, { smartBind: sel, label: (rem.facia.pads[slotKey] && rem.facia.pads[slotKey].label) || sel.autoLabel, sublabel: sel.autoSublabel, icon: (rem.facia.pads[slotKey] && rem.facia.pads[slotKey].icon) || sel.autoIcon });
          const anyVirt = (self._haSmartRules || []).some((ru) => String(ru.remoteHex || "").toUpperCase() === String(rem.hex || "").toUpperCase() && ru.virtualOnly);
          rem.facia.virtual_only = anyVirt; rem.virtual_only = anyVirt;
          await self._hass.callApi("POST", "milight_remote_studio/studio_meta", { hex_id: rem.hex, facia: rem.facia, managed_by: "smarthome" }).catch(() => {});
        },
        onDeleteRule: async (ruleId) => {
          const res = await self._hass.callApi("POST", "milight_remote_studio/smart_rules", { op: "delete", id: ruleId });
          self._haSmartRules = res.rules || [];
        },
        onCreateCustomRemote: async ({ baseRem, virtualOnly }) => {
          const bMod = (baseRem && (baseRem.visual_model || baseRem.model)) || "B8";
          const randId = Math.floor(0x5100 + Math.random() * 0x2E00);
          const newHex = "0x" + randId.toString(16).toUpperCase();
          const newName = (virtualOnly ? "[Virtual] " : "Smart ") + ((baseRem && baseRem.name) || bMod);
          const facia = { enabled: true, managed_by: "smarthome", managed_platform: "ha", virtual_only: Boolean(virtualOnly), pads: {} };
          const item = { device_id: randId, hex: newHex, name: newName, remote_type: (baseRem && baseRem.remote_type) || "fut089", visual_model: bMod, num_zones: (baseRem && baseRem.num_zones) || 8, linked_hex_id: (!virtualOnly && baseRem) ? baseRem.hex : "", virtual_only: Boolean(virtualOnly), is_virtual_base: Boolean(virtualOnly), facia };
          self._remotes = (self._remotes || []).concat([item]);
          await self._hass.callApi("POST", "milight_remote_studio/studio_meta", { hex_id: newHex, device_id: randId, name: newName, visual_model: bMod, linked_hex_id: item.linked_hex_id, facia, managed_by: "smarthome" }).catch(() => {});
          return newHex;
        },
        onLinkPhysical: async (rem, physHex) => {
          rem.linked_hex_id = physHex || "";
          await self._hass.callApi("POST", "milight_remote_studio/studio_meta", { hex_id: rem.hex, linked_hex_id: rem.linked_hex_id, facia: rem.facia || { enabled: true }, managed_by: "smarthome" }).catch(() => {});
        },
        onStageAction: (rem, act, val, z) => self._throttledSend(rem.hex, z, act, val),
        onOpenStencilStudio: (rem) => { self._selHex = rem.hex; self._openHaStencilDesigner(rem); },
        onOpenSampleCatalog: () => { const b = self.querySelector("#openSampleLabSideBtn"); if (b) b.click(); },
        onOpenQr: (rem) => { self._selHex = rem.hex; const b = self.querySelector("#openHubStencilStudioBtn2"); if (b) b.click(); },
        onPrint1to1: (rem) => { self._selHex = rem.hex; const b = self.querySelector("#openPrintSheetBtn"); if (b) b.click(); },
        onDownloadSvg: (rem) => { self._selHex = rem.hex; const b = self.querySelector("#dlSvg1to1Btn"); if (b) b.click(); },
        onDownloadPod: (rem) => { self._selHex = rem.hex; const b = self.querySelector("#openHubStencilStudioBtn2"); if (b) b.click(); }
      });
    } else {
      this._wbInstance.render();
    }
  }

  _refreshStudioView() {
    this._syncHaSmartWorkbench();
    this._remotes = (this._remotes || []).map((r, i) => this._normalizeRemoteRecord(r, i)).filter(Boolean);
    if (this._remotes.length && !this._remotes.some((r) => String(r.hex || '').toUpperCase() === String(this._selHex || '').toUpperCase())) {
      this._selHex = this._remotes[0].hex;
    }
    const C = window.MiBoxerCatalog;
    const strip = this.querySelector("#remStrip");
    if (strip && C) {
      const _rfMode = this._remSidebarFilter || "all";
      const _isSampleItem = (r) => Boolean(r.isSampleCatalog || /^0xS/i.test(String(r.hex || "")));
      const _isCustItem = (r, mod) => Boolean((mod && mod.isCustom) || /^CUST_/i.test(String(r.visual_model || r.model || "")) || (r.facia && r.facia.enabled));
      const _baseKeyOf = (r, mod) => {
        const raw = (mod && (mod.baseModel || mod.base_model || mod.base)) || r.base_model || r.model || (mod && mod.id) || "";
        return String(raw).replace(/-B$/i, "").toUpperCase();
      };
      const _filtered = this._remotes.filter((r) => {
        if (_rfMode === "samples") return _isSampleItem(r) || /\[Showcase\]/i.test(String(r.name || ""));
        if (_rfMode === "hub") return !_isSampleItem(r);
        return true;
      });
      const _physRows = [];
      const _custRows = [];
      _filtered.forEach((r) => {
        const mod = this._resolveModel(r);
        if (_isCustItem(r, mod)) _custRows.push({ r, mod });
        else _physRows.push({ r, mod });
      });
      const _orderedRows = [];
      const _placedCust = new Set();
      _physRows.forEach(({ r, mod }) => {
        const pHx = String(r.hex || "").toUpperCase();
        const pBk = _baseKeyOf(r, mod);
        const canSt = Boolean(C.isCapacitiveFlatPanel && C.isCapacitiveFlatPanel(mod));
        _orderedRows.push({ r, mod, isChild: false, parentRem: null, canStencil: canSt });
        // Place explicitly linked stencils first, then compatible base-model stencils right underneath!
        _custRows.forEach((ch) => {
          const cHx = String(ch.r.hex || "").toUpperCase();
          if (_placedCust.has(cHx)) return;
          const lHx = String(ch.r.linked_hex_id || "").toUpperCase();
          if (lHx === pHx || (!lHx && _baseKeyOf(ch.r, ch.mod) === pBk && !_isSampleItem(ch.r))) {
            _placedCust.add(cHx);
            _orderedRows.push({ r: ch.r, mod: ch.mod, isChild: true, parentRem: r, canStencil: true });
          }
        });
      });
      _custRows.forEach((ch) => {
        const cHx = String(ch.r.hex || "").toUpperCase();
        if (!_placedCust.has(cHx)) {
          _orderedRows.push({ r: ch.r, mod: ch.mod, isChild: false, parentRem: null, canStencil: true });
        }
      });

      strip.innerHTML = _orderedRows.map(({ r, mod, isChild, parentRem, canStencil }, idx) => {
        const hx = String(r.hex || "").toUpperCase();
        const sel = hx === String(this._selHex || "").toUpperCase() ? "selected" : "";
        const z = this._activeZones[hx] ?? (hx === String(this._selHex || "").toUpperCase() ? this._selZone : 1);
        const tel = this._lastTelemetry[hx];
        const pillHtml = tel ? `<span class="src-pill ${tel.source}">${tel.source === "rf" ? "🟢 RF" : "🟠 UI"}</span>` : "";
        const lHx = String(r.linked_hex_id || "").toUpperCase();
        const linkedParent = lHx ? this._remotes.find((p) => String(p.hex || "").toUpperCase() === lHx) : null;
        const childChildren = this._remotes.filter((c) => String(c.linked_hex_id || "").toUpperCase() === hx);

        const capBadge = linkedParent
          ? `<span style="font-size:11.5px;padding:1px 6px;border-radius:4px;background:#dcfce7;color:#166534;border:1px solid #86efac;font-weight:800;">↳ Linked Overlay &rarr; ${linkedParent.name || lHx} (${lHx})</span>`
          : (isChild && parentRem
            ? `<span style="font-size:11.5px;padding:1px 6px;border-radius:4px;background:#eff6ff;color:#1e40af;font-weight:700;">↳ Stencil for ${parentRem.hex}</span>`
            : (childChildren.length
              ? `<span style="font-size:11.5px;padding:1px 6px;border-radius:4px;background:#e0f2fe;color:#0369a1;font-weight:800;">📡 Base Hardware (${childChildren.length} Linked Stencil)</span>`
              : (canStencil
                ? `<span style="font-size:11.5px;padding:1px 5px;border-radius:4px;background:#ecfdf5;color:#047857;font-weight:700;">Capacitive Panel</span>`
                : `<span style="font-size:11.5px;padding:1px 5px;border-radius:4px;background:#f1f5f9;color:#475569;font-weight:600;">Handheld RF</span>`)));

        const cardStyle = isChild
          ? "margin-left:14px;border-left:3px solid #16a34a;background:rgba(22,163,74,0.05);"
          : (canStencil ? "border-color:rgba(2,132,199,0.35);" : "");

        const thumbSvg = C.renderModelSvg(mod, { size: "thumb", activeZone: z, uid: `card${idx}`, facia: r.facia, touchZones: r.touch_zones });
        return `<div class="rem-card ${sel}" data-hex="${r.hex}" data-hex-up="${hx}" style="${cardStyle}">
          <div class="rem-thumb">${thumbSvg}</div>
          <div style="flex:1;min-width:0;">
            <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;margin-bottom:3px;">${capBadge}</div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
              <h3 style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${r.name || mod.name}</h3>
              <span class="pill-slot">${pillHtml}</span>
            </div>
            <div class="meta"><b>${mod.baseModel || mod.id}</b> &middot; <code>${r.hex}</code> &middot; ${r.zones || mod.zones || 4}Z</div>
            <div class="telem-foot">${tel ? tel.text : "Idle — press remote or drag faceplate"}</div>
          </div>
        </div>`;
      }).join("");
      this._remotes.forEach((r) => {
        const hx = String(r.hex || "").toUpperCase();
        const z = this._activeZones[hx] ?? 1;
        const cardThumb = strip.querySelector(`.rem-card[data-hex-up="${hx}"] .rem-thumb`);
        this._renderAnalogIndicators(cardThumb, hx, z);
      });
      strip.querySelectorAll(".rem-card").forEach((c) => {
        c.onclick = () => {
          this._selHex = c.dataset.hex;
          const z = this._activeZones[this._selHex.toUpperCase()];
          if (z !== undefined) this._selZone = z;
          this._refreshStudioView();
        };
      });
    }

    const rem = this._remotes.find((r) => String(r.hex || "").toUpperCase() === this._selHex.toUpperCase()) || this._remotes[0];
    const fpBox = this.querySelector("#faceplateBox");
    if (fpBox && C && rem) {
      const hx = String(rem.hex || "").toUpperCase();
      const mod = this._resolveModel(rem);
      this.querySelector("#fpTitle").textContent = `${rem.name || mod.name} (${rem.hex})`;
      this.querySelector("#fpSub").textContent = `${mod.name} — ${mod.sub || ""}`;

      fpBox.innerHTML = C.renderModelSvg(mod, { activeZone: this._selZone, uid: "mainfp", facia: rem.facia, touchZones: rem.touch_zones });
      this._mountOverlays(fpBox, rem, this._selZone);

      // Bind mouse clicks on pre-rendered custom stencil segmented pads (.mbx-seg-hit: hue_seg_*, sat_seg_*, cct_seg_*, bri_seg_*)!
      fpBox.querySelectorAll(".mbx-seg-hit").forEach((segEl) => {
        const segAct = segEl.getAttribute("data-seg-act") || "";
        if (!segAct) return;
        segEl.style.cursor = "pointer";
        if (this._baseAct === segAct) segEl.classList.add("mbx-selected");
        segEl.onclick = (ev) => {
          ev.stopPropagation();
          this._baseAct = segAct;
          const mSeg = segAct.match(/_(\d+)$/);
          const segIdx = mSeg ? Number(mSeg[1]) : 1;
          const finalAct = this._computedAction();
          this._triggerVisualFeedback(this._selHex, finalAct, this._selZone, "ui", segIdx);
          this._mirrorVirtualAcrossPair(rem, finalAct, segIdx, this._selZone);
          this._throttledSend(this._selHex, this._selZone, finalAct, segIdx);
          this._updateYaml();
        };
      });

      const svgEl = fpBox.querySelector("svg");
      const tz = normTouchZones(rem.touch_zones);
      const zBit = this._selZone < 16 ? (1 << this._selZone) : 0x8000;

      if (svgEl && !(tz.hue_ring.enabled && ((tz.hue_ring.zone_mask ?? 0xFFFF) & zBit))) {
        this._bindHueWheelInteractive(svgEl);
      }

      fpBox.querySelectorAll(".mbx-hit").forEach((el) => {
        const act = el.getAttribute("data-act") || "";
        const zAttr = el.getAttribute("data-zone");
        if (act === "hue") return; // Handled cleanly by unified _bindHueWheelInteractive ring!

        const _pKey = el.getAttribute("data-pad-key") || ""; const _tag = el.tagName.toLowerCase(); const _isDiscBtn = /^(btn_|center_|zone_|stk_)/i.test(_pKey) || _tag === "text" || _tag === "polygon" || Boolean(el.querySelector && el.querySelector("polygon")) || (_tag === "circle" && el.getAttribute("fill") !== "none" && parseFloat(el.getAttribute("r") || "0") < 25);
        if (ANALOG_ACTS.has(act) && !_isDiscBtn && svgEl) {
          const segBlocked =
            ((act === "kelvin" || act === "color_temp") && tz.cct_bar.enabled && ((tz.cct_bar.zone_mask ?? 0xFFFF) & zBit)) ||
            (act === "saturation" && tz.sat_bar.enabled && ((tz.sat_bar.zone_mask ?? 0xFFFF) & zBit)) ||
            (act === "brightness" && tz.bri_bar.enabled && ((tz.bri_bar.zone_mask ?? 0xFFFF) & zBit));
          if (!segBlocked) {
            this._bindBarInteractive(svgEl, el, act);
            return;
          }
        }

        if (act && act !== "zone" && !ANALOG_ACTS.has(act) && act === this._baseAct) {
          el.classList.add("mbx-selected");
        }
        el.onclick = (ev) => {
          ev.stopPropagation();
          let zoneChanged = false;
          if (zAttr !== null && zAttr !== "") {
            const nz = Number(zAttr);
            if (nz !== this._selZone) zoneChanged = true;
            this._selZone = nz;
            this._activeZones[hx] = nz;
          }
          if (act === "zone") {
            this._refreshStudioView();
            this._pulseHits(fpBox, "zone", this._selZone, "fire-ui");
            return;
          }
          if (act === "zone_on") this._baseAct = "on";
          else if (act === "zone_off") this._baseAct = "off";
          else if (act) this._baseAct = act;

          if (zoneChanged) this._refreshStudioView();
          const finalAct = this._computedAction();
          this._triggerVisualFeedback(this._selHex, finalAct, this._selZone, "ui");
          this._mirrorVirtualAcrossPair(rem, finalAct, undefined, this._selZone);
          this._throttledSend(this._selHex, this._selZone, finalAct);
          this._updateYaml();
        };
      });

      this._renderOverlayLabelsOnSvg(svgEl, hx);
      this._syncTargetPicker(svgEl, hx);
      this._renderAnalogIndicators(fpBox, hx, this._selZone);
      this._renderHaLinkBar();
      this._renderCalBanner();

      const pair = this._findLinkedPair(rem);
      const modeTabs = this.querySelector("#haPairModeTabs");
      const compWrap = this.querySelector("#companionWrap");
      const compBox = this.querySelector("#companionBox");
      const pTag = this.querySelector("#fpPrimaryTag");
      if (compWrap) compWrap.style.display = "none";
      if (compBox) { compBox.innerHTML = ""; compBox.dataset.hexUp = ""; }

      const isCustRem = String(mod.id || "").startsWith("CUST_") || Boolean(rem.facia && rem.facia.enabled);
      if (isCustRem && modeTabs) {
        const custTarget = pair ? pair.custom : rem;
        const custMod = this._resolveModel(custTarget);
        const baseId = custMod.baseModel || custMod.base || (pair ? this._resolveModel(pair.physical).id : mod.id);
        const physMod = pair ? this._resolveModel(pair.physical) : (C.MODELS.find((m) => m.id === baseId && !m.isCustom) || mod);
        const peelPct = Math.max(0, Math.min(100, Number(this._peelPct || 0)));
        if (pTag) {
          pTag.innerHTML = pair
            ? `<span style="color:#16a34a">🟢 Paired Overlay <code>${pair.custom.hex}</code> ⇄ Bare <code>${pair.physical.hex}</code> (${physMod.id})</span>`
            : `<span>🎨 Custom Stencil Overlay over Bare ${physMod.id}</span>`;
        }
        modeTabs.innerHTML = `
          <div style="display:flex;align-items:center;justify-content:center;gap:8px;flex-wrap:wrap;padding:6px 10px;border-radius:9px;background:rgba(2,132,199,0.08);border:1px solid rgba(2,132,199,0.3);font-size:11.5px;">
            <button type="button" id="haPeelBtn" class="${peelPct >= 50 ? '' : 'sec'}" style="padding:4px 10px;font-size:11.5px;">
              ${peelPct >= 85 ? '🩹 Re-Apply Stencil' : (peelPct > 10 ? '🩹 Peel Fully (100%)' : '🩹 Peel Back Stencil')}
            </button>
            <input id="haPeelSlider" type="range" min="0" max="100" value="${peelPct}" style="width:110px;cursor:pointer;accent-color:#0369a1;" title="Peel back custom stencil to see original remote underneath" />
            <span id="haPeelReadout" style="font-weight:700;min-width:110px;">${peelPct === 0 ? 'Stencil On (0%)' : (peelPct >= 98 ? `Bare ${physMod.id}` : `Peeled ${Math.round(peelPct)}%`)}</span>
            <button type="button" id="haOpenQrLiveBtn" style="padding:4px 10px;font-size:11.5px;background:#059669;border-color:#059669;color:#fff;">📱 Phone QR &amp; Live 3D</button>
            <button type="button" id="haOpenFsGlowBtn" style="padding:4px 10px;font-size:11.5px;background:#0f172a;border-color:#334155;color:#6ee7b7;">🌙 Fullscreen + Glow</button>
          </div>`;

        // Stack bare physical SVG underneath custom stencil SVG inside faceplateBox for real-world diagonal corner peel!
        if (String(rem.hex).toUpperCase() !== String(custTarget.hex).toUpperCase()) {
          // User clicked physical card: still show its linked custom stencil with peel-back capability!
          fpBox.innerHTML = C.renderModelSvg(custMod, { activeZone: this._selZone, uid: "mainfp", facia: custTarget.facia, touchZones: custTarget.touch_zones });
          this._mountOverlays(fpBox, custTarget, this._selZone);
        }
        const overSvgHtml = fpBox.innerHTML;
        const bareHtml = C.renderModelSvg(physMod, { activeZone: this._selZone, uid: "barefp", facia: null, touchZones: null });
        fpBox.innerHTML = `
          <div id="haPeelStack" style="position:relative;display:inline-grid;place-items:center;padding:4px;">
            <div id="haBareLayer" style="grid-area:1/1;display:flex;justify-content:center;align-items:center;">${bareHtml}</div>
            <div id="haStencilLayer" style="grid-area:1/1;position:relative;z-index:2;display:flex;justify-content:center;align-items:center;transition:clip-path .22s ease;filter:drop-shadow(-3px 5px 8px rgba(15,23,42,.26));">${overSvgHtml}</div>
            <div id="haPeelFlap" style="position:absolute;inset:4px;z-index:3;pointer-events:none;background:linear-gradient(225deg,rgba(241,245,249,.96),rgba(148,163,184,.88));filter:drop-shadow(-5px 6px 9px rgba(15,23,42,.32));transition:clip-path .22s ease,opacity .2s ease;"></div>
            <div id="haPeelCorner" title="Click corner to peel back stencil" style="position:absolute;top:2px;right:2px;width:38px;height:38px;z-index:4;cursor:pointer;border-radius:0 9px 0 24px;background:linear-gradient(225deg,rgba(148,163,184,.38) 0%,rgba(255,255,255,.9) 48%,rgba(15,23,42,.18) 52%,transparent 56%);"></div>
          </div>`;

        const bareBox = fpBox.querySelector("#haBareLayer");
        const overBox = fpBox.querySelector("#haStencilLayer");
        const flapEl  = fpBox.querySelector("#haPeelFlap");
        const physHex = pair ? String(pair.physical.hex).toUpperCase() : hx;
        this._renderAnalogIndicators(bareBox, physHex, this._selZone);
        this._renderAnalogIndicators(overBox, String(custTarget.hex).toUpperCase(), this._selZone);

        // Mount full Interactive Stage (sliders, step-cycles, long-hold & live 3D Virtual Twin dispatch!) right on HA Main Panel!
        if (!this._haMainStepState) this._haMainStepState = {};
        if (window.MiLightRemoteStudio && window.MiLightRemoteStudio.mountInteractiveStage && overBox) {
          const bMod = C.resolveBaseModel ? C.resolveBaseModel(custMod) : custMod;
          const fLive = JSON.parse(JSON.stringify(custTarget.facia || custMod.facia || { enabled: true, pads: {} }));
          // Guarantee Sample/Showcase remotes on HA Main Page also have live X->Y% sliders enabled even if cached!
          if (fLive.pads) {
            const p = fLive.pads;
            const anySl = Object.values(p).some(x => x && x.segmentMode === 'slider');
            if (!anySl && String(bMod.id).toUpperCase().startsWith('K6')) {
              if (p.hue_seg_1) Object.assign(p.hue_seg_1, { segmentMode: 'slider', sliderMin: 10, sliderMax: 100, sublabel: '10→100%', multifunc: { enabled: false } });
              if (p.hue_seg_3) Object.assign(p.hue_seg_3, { segmentMode: 'slider', sliderMin: 100, sliderMax: 0, sublabel: '100→0%', multifunc: { enabled: false } });
              if (p.hue_seg_6) Object.assign(p.hue_seg_6, { segmentMode: 'slider', sliderMin: 0, sliderMax: 100, sublabel: '0→100%', multifunc: { enabled: false } });
            }
          }
          window.MiLightRemoteStudio.mountInteractiveStage(overBox, {
            model: custMod,
            size: 'large',
            hexId: custTarget.hex,
            linkedHexId: custTarget.linked_hex_id || (pair ? pair.physical.hex : ''),
            uid: 'ha_main_live_over',
            maxHeight: 'clamp(380px, calc(100vh - 275px), 650px)',
            squareHeight: 'clamp(360px, 52vh, 480px)',
            facia: fLive,
            touchZones: custTarget.touch_zones || custMod.touchZones,
            activeZone: this._selZone,
            stepState: this._haMainStepState,
            hasBoundDevice: true,
            pinTouchPuck: true,
            onZoneChange: (zNext) => {
              this._selZone = Number(zNext);
              this._activeZones[String(custTarget.hex || '').toUpperCase()] = this._selZone;
              this._updateYaml();
            },
            onAction: async (act, val, zNext, customMsg, meta) => {
              const padKey = (meta && meta.padKey) || act;
              this._baseAct = padKey;
              this._selZone = Number(zNext ?? this._selZone);
              this._updateYaml();

              // 1) Drive 3D Smart Home Twin (:8588) virtual devices live!
              if (this._liveSend && window.MiLightRemoteStudio.dispatchTo3dTwin) {
                const entryObj = {
                  id: custTarget.hex,
                  name: custTarget.name || custMod.name,
                  hexId: custTarget.hex,
                  facia: fLive,
                  touchZones: custTarget.touch_zones || custMod.touchZones,
                  suggested_bindings: custTarget.suggested_bindings || custMod.suggestedBindings || []
                };
                const twinStatus = await window.MiLightRemoteStudio.dispatchTo3dTwin(entryObj, bMod, act, val, this._selZone, meta);
                const toast = this.querySelector("#liveToast");
                if (toast) {
                  toast.className = "live-toast ui show";
                  toast.textContent = twinStatus ? `🟠 ${customMsg || (padKey + '=' + val)}  •  ${twinStatus}` : `🟠 ${customMsg || (padKey + '=' + val)}`;
                  clearTimeout(toast._t);
                  toast._t = setTimeout(() => toast.classList.remove("show"), 1800);
                }
                const stLine = this.querySelector("#status");
                if (stLine && twinStatus) stLine.textContent = `🟢 Live Virtual Dispatch: ${customMsg || padKey} → ${twinStatus}`;
              }

              // 2) Also drive matching Home Assistant Twin virtual entity directly via this._hass if registered in HA!
              if (this._liveSend && this._hass && this._hass.states) {
                const pCfg = (fLive.pads && fLive.pads[padKey]) || {};
                const hint = `${padKey} ${pCfg.label || ''} ${pCfg.icon || ''}`.toLowerCase();
                const allIds = Object.keys(this._hass.states);
                const findHaEntity = (kw, domPref) => allIds.find(id => (!domPref || id.startsWith(domPref + '.')) && kw.test(id.toLowerCase()));
                const isSlider = Boolean(meta && meta.gesture === 'slider');
                const isHoldOff = Boolean(meta && meta.gesture === 'long_hold' && meta.holdToggleOn === false);
                try {
                  if (/blind/.test(hint)) {
                    const eid = findHaEntity(/z2_study_blinds|study_blinds|blind/, 'cover');
                    if (eid) await this._hass.callService('cover', isSlider ? 'set_cover_position' : (isHoldOff ? 'close_cover' : 'toggle'), isSlider ? { entity_id: eid, position: Number(val) } : { entity_id: eid });
                  } else if (/curtain|drape/.test(hint)) {
                    const eid = findHaEntity(/z1_living_curtains|curtain/, 'cover');
                    if (eid) await this._hass.callService('cover', isSlider ? 'set_cover_position' : (isHoldOff ? 'close_cover' : 'toggle'), isSlider ? { entity_id: eid, position: Number(val) } : { entity_id: eid });
                  } else if (/garage/.test(hint)) {
                    const eid = findHaEntity(/z6_garage|garage/, 'cover');
                    if (eid) await this._hass.callService('cover', 'toggle', { entity_id: eid });
                  } else if (/gate/.test(hint)) {
                    const eid = findHaEntity(/z7_entrance_gate|gate/, 'cover');
                    if (eid) await this._hass.callService('cover', 'toggle', { entity_id: eid });
                  } else if (/sprinkler|lawn/.test(hint)) {
                    const eid = findHaEntity(/z8_lawn_sprinklers|sprinkler/, 'switch') || findHaEntity(/sprinkler/, null);
                    if (eid) {
                      const dom = eid.split('.')[0];
                      await this._hass.callService(dom, isSlider ? (Number(val) > 5 ? 'turn_on' : 'turn_off') : 'toggle', { entity_id: eid });
                    }
                  } else if (/\bfan\b/.test(hint)) {
                    const eid = findHaEntity(/z4_lounge_fan|lounge_fan|fan/, 'fan');
                    if (eid) {
                      if (isHoldOff) await this._hass.callService('fan', 'turn_off', { entity_id: eid });
                      else if (isSlider || (pCfg.multifunc && pCfg.multifunc.enabled)) await this._hass.callService('fan', 'set_percentage', { entity_id: eid, percentage: Number(val) });
                      else await this._hass.callService('fan', 'toggle', { entity_id: eid });
                    }
                  } else if (/\bac\b|climate|split/.test(hint)) {
                    const eid = findHaEntity(/z3_bedroom_split_ac|split_ac|ac/, 'climate');
                    if (eid) {
                      if (isHoldOff) await this._hass.callService('climate', 'turn_off', { entity_id: eid });
                      else {
                        const temp = Math.round(17 + (Number(val || 50) / 100) * 10);
                        await this._hass.callService('climate', 'set_temperature', { entity_id: eid, temperature: temp, hvac_mode: temp >= 24 ? 'heat' : 'cool' });
                      }
                    }
                  } else if (/light|driveway|dimmer/.test(hint)) {
                    const eid = findHaEntity(/driveway_lights|lounge/, 'light');
                    if (eid) await this._hass.callService('light', isSlider ? 'turn_on' : 'toggle', isSlider ? { entity_id: eid, brightness_pct: Number(val) } : { entity_id: eid });
                  }
                } catch (_) {}
              }

              // 3) Fire normal Studio virtual event for real Hub remotes
              if (!String(custTarget.hex || '').toUpperCase().startsWith('0XS')) {
                this._throttledSend(custTarget.hex, this._selZone, padKey, val);
              }
            }
          });
        }
        const bindLayerClicks = (layerBox, targetRem) => {
          if (layerBox === overBox && window.MiLightRemoteStudio && window.MiLightRemoteStudio.mountInteractiveStage) return;
          if (!layerBox || !targetRem) return;
          const tHx = String(targetRem.hex || "").toUpperCase();
          layerBox.querySelectorAll(".mbx-seg-hit").forEach((segEl) => {
            const segAct = segEl.getAttribute("data-seg-act") || "";
            if (!segAct) return;
            segEl.style.cursor = "pointer";
            segEl.onclick = (ev) => {
              ev.stopPropagation();
              this._baseAct = segAct;
              const mSeg = segAct.match(/_(\d+)$/);
              const segIdx = mSeg ? Number(mSeg[1]) : 1;
              const finalAct = this._computedAction();
              this._triggerVisualFeedback(targetRem.hex, finalAct, this._selZone, "ui", segIdx);
              this._mirrorVirtualAcrossPair(targetRem, finalAct, segIdx, this._selZone);
              this._throttledSend(targetRem.hex, this._selZone, finalAct, segIdx);
              this._updateYaml();
            };
          });
          const sEl = layerBox.querySelector("svg");
          const lTz = normTouchZones(targetRem === custTarget ? custTarget.touch_zones : null);
          const lBit = this._selZone < 16 ? (1 << this._selZone) : 0x8000;
          if (sEl && !(lTz.hue_ring.enabled && ((lTz.hue_ring.zone_mask ?? 0xFFFF) & lBit))) {
            this._bindHueWheelInteractive(sEl);
          }
          layerBox.querySelectorAll(".mbx-hit").forEach((el) => {
            const act = el.getAttribute("data-act") || "";
            const zAttr = el.getAttribute("data-zone");
            if (act === "hue") return;
            const _pk2 = el.getAttribute("data-pad-key") || ""; const _tg2 = el.tagName.toLowerCase(); const _disc2 = /^(btn_|center_|zone_|stk_)/i.test(_pk2) || _tg2 === "text" || _tg2 === "polygon" || (_tg2 === "circle" && el.getAttribute("fill") !== "none" && parseFloat(el.getAttribute("r") || "0") < 25);
            if (ANALOG_ACTS.has(act) && !_disc2 && sEl && targetRem !== custTarget) {
              this._bindBarInteractive(sEl, el, act);
              return;
            }
            el.onclick = (ev) => {
              ev.stopPropagation();
              if (zAttr !== null && zAttr !== "") {
                this._selZone = Number(zAttr);
                this._activeZones[tHx] = this._selZone;
                if (act === "zone") { this._refreshStudioView(); return; }
              }
              this._baseAct = act === "zone_on" ? "on" : (act === "zone_off" ? "off" : act);
              const finalAct = this._computedAction();
              this._triggerVisualFeedback(targetRem.hex, finalAct, this._selZone, "ui");
              this._mirrorVirtualAcrossPair(targetRem, finalAct, undefined, this._selZone);
              this._throttledSend(targetRem.hex, this._selZone, finalAct);
              this._updateYaml();
            };
          });
        };
        bindLayerClicks(overBox, custTarget);
        bindLayerClicks(bareBox, pair ? pair.physical : rem);

        const setHaPeel = (val, scrub) => {
          this._peelPct = Math.max(0, Math.min(100, Number(val) || 0));
          const p = this._peelPct;
          const d = (p / 100) * 200;
          let overClip = "polygon(0% 0%, 100% 0%, 100% 100%, 0% 100%)", flapClip = "polygon(100% 0%,100% 0%,100% 0%)", fOp = 0;
          if (p >= 99.5) {
            overClip = "polygon(0% 100%, 0% 100%, 0% 100%)";
          } else if (p > 0.5 && d <= 100) {
            const xc = 100 - d, yc = d;
            overClip = `polygon(0% 0%, ${xc.toFixed(1)}% 0%, 100% ${yc.toFixed(1)}%, 100% 100%, 0% 100%)`;
            flapClip = `polygon(${xc.toFixed(1)}% 0%, 100% ${yc.toFixed(1)}%, ${Math.max(0, xc - d*0.28).toFixed(1)}% ${Math.min(100, yc + d*0.28).toFixed(1)}%)`;
            fOp = 0.92;
          } else if (p > 0.5) {
            const r2 = 200 - d, xb = r2, yl = 100 - r2;
            overClip = `polygon(0% ${yl.toFixed(1)}%, ${xb.toFixed(1)}% 100%, 0% 100%)`;
            flapClip = `polygon(0% ${yl.toFixed(1)}%, ${xb.toFixed(1)}% 100%, ${(xb*0.55).toFixed(1)}% ${(yl+(100-yl)*0.45).toFixed(1)}%)`;
            fOp = Math.max(0.18, r2 / 110);
          }
          if (overBox) {
            overBox.style.transition = scrub ? "none" : "clip-path .22s ease";
            overBox.style.clipPath = overClip;
            overBox.style.pointerEvents = p >= 85 ? "none" : "auto";
          }
          if (flapEl) {
            flapEl.style.transition = scrub ? "none" : "clip-path .22s ease, opacity .2s ease";
            flapEl.style.clipPath = flapClip;
            flapEl.style.opacity = String(fOp);
          }
          const rd = modeTabs.querySelector("#haPeelReadout");
          if (rd) rd.textContent = p === 0 ? "Stencil On (0%)" : (p >= 98 ? `Bare ${physMod.id}` : `Peeled ${Math.round(p)}%`);
          const pb = modeTabs.querySelector("#haPeelBtn");
          if (pb) pb.textContent = p >= 85 ? "🩹 Re-Apply Stencil" : (p > 10 ? "🩹 Peel Fully (100%)" : "🩹 Peel Back Stencil");
          const sl = modeTabs.querySelector("#haPeelSlider");
          if (sl && Number(sl.value) !== Math.round(p)) sl.value = String(Math.round(p));
        };
        const stepPeel = () => {
          const curP = Number(this._peelPct || 0);
          setHaPeel(curP < 40 ? 52 : (curP < 92 ? 100 : 0), false);
        };
        const pb = modeTabs.querySelector("#haPeelBtn"); if (pb) pb.onclick = stepPeel;
        const buildPubRecForCur = () => {
          const bId = custMod.baseModel || custMod.base || custMod.id || 'K6';
          const cleanId = String(custTarget.hex || 'CUSTOM').toUpperCase();
          const fClone = JSON.parse(JSON.stringify(custTarget.facia || custMod.facia || { enabled: true, pads: {} }));
          if (fClone.bgImage && fClone.bgImage.presetId && C.buildDynamicFaciaArtwork) {
            fClone.bgImage.dataUrl = C.buildDynamicFaciaArtwork(bId, custTarget.touch_zones || custMod.touchZones, fClone.bgImage.presetId);
          }
          const rec = {
            id: cleanId,
            name: custTarget.name || custMod.name || bId,
            baseModelId: bId,
            hexId: custTarget.hex || '0x8A10',
            hubBase: this._getHubUrl(),
            facia: fClone,
            touchZones: JSON.parse(JSON.stringify(custTarget.touch_zones || custMod.touchZones || {})),
            suggested_bindings: custTarget.suggested_bindings || custMod.suggestedBindings || []
          };
          if (window.MiLightRemoteStudio && window.MiLightRemoteStudio.openPublishQrModal) {
            try { localStorage.setItem('mlrs_published_remotes_v1', JSON.stringify([rec, ...(window.MiLightRemoteStudio.loadPublishedRemotes ? window.MiLightRemoteStudio.loadPublishedRemotes().filter(x => x && x.id !== rec.id) : [])].slice(0, 20))); } catch (_) {}
          }
          return rec;
        };
        const qrB = modeTabs.querySelector("#haOpenQrLiveBtn");
        if (qrB) qrB.onclick = () => {
          const rec = buildPubRecForCur();
          if (window.MiLightRemoteStudio && window.MiLightRemoteStudio.openPublishQrModal) {
            window.MiLightRemoteStudio.openPublishQrModal(rec, {});
          }
        };
        const fsB = modeTabs.querySelector("#haOpenFsGlowBtn");
        if (fsB) fsB.onclick = () => {
          const rec = buildPubRecForCur();
          if (window.MiLightRemoteStudio && window.MiLightRemoteStudio.mountPublishedWebRemoteView) {
            const ov = window.MiLightRemoteStudio.mountPublishedWebRemoteView(rec.id, { directEntry: rec });
            // Auto-click Night Glow button if user clicked Fullscreen + Glow!
            setTimeout(() => { const nb = ov && ov.querySelector('#mlrsWebNightBtn'); if (nb) nb.click(); }, 60);
          }
        };
        const pc = fpBox.querySelector("#haPeelCorner"); if (pc) pc.onclick = stepPeel;
        const sl = modeTabs.querySelector("#haPeelSlider");
        if (sl) {
          sl.oninput = (e) => setHaPeel(e.target.value, true);
          sl.onchange = (e) => setHaPeel(e.target.value, false);
        }
        setHaPeel(peelPct, true);
      } else if (pair && modeTabs) {
        if (pTag) pTag.innerHTML = `<span style="color:#0369a1">📡 Bare Factory Hardware <code>${rem.hex}</code> &middot; Linked Stencil: <b>${pair.custom.name || pair.custom.hex}</b></span>`;
        modeTabs.innerHTML = `<div style="display:flex;justify-content:center;gap:8px;margin-bottom:4px;"><button type="button" id="haJumpOverlayBtn" style="padding:4px 12px;font-size:11.5px;background:#16a34a;border-color:#15803d;color:#fff;">🎨 Switch to Linked Stencil (${pair.custom.name || pair.custom.hex}) &rarr;</button></div>`;
        const jb = modeTabs.querySelector("#haJumpOverlayBtn");
        if (jb) jb.onclick = () => { this._selHex = pair.custom.hex; this._peelPct = 0; this._refreshStudioView(); };
      } else {
        if (modeTabs) modeTabs.innerHTML = "";
        if (pTag) pTag.textContent = "";
      }
    }

    const badge = this.querySelector("#selSummary");
    if (badge) { badge.textContent = `${this._selHex} · Zone ${this._selZone} · ${this._computedAction()}`; }
    this._updateYaml();
  }


  _labelMapForHex(hx) {
    const k = String(hx || this._selHex).toUpperCase();
    if (!this._customLabels[k]) this._customLabels[k] = {};
    return this._customLabels[k];
  }

  _labelKey(act, zone) {
    if (act === "zone" && zone !== undefined && zone !== null && zone !== "") return `zone:${zone}`;
    return String(act || "");
  }


  _iconMapForHex(hx) {
    const k = String(hx || this._selHex).toUpperCase();
    if (!this._customIcons[k]) this._customIcons[k] = {};
    return this._customIcons[k];
  }

  _collectPanelTargets(svgEl) {
    const list = [];
    const seen = new Set();
    if (!svgEl) return list;
    svgEl.querySelectorAll(".mbx-hit").forEach((el) => {
      const act = el.getAttribute("data-act") || "";
      if (!act) return;
      const zAttr = el.getAttribute("data-zone");
      const key = this._labelKey(act, zAttr);
      if (seen.has(key)) return;
      seen.add(key);
      const labelTxt = (act === "zone" && zAttr !== null) ? (zAttr === "0" ? "All Zones" : `Zone ${zAttr}`) : act;
      list.push({ key, label: `${labelTxt} (${key})` });
    });
    svgEl.querySelectorAll(".mbx-seg-hit").forEach((el) => {
      const segAct = el.getAttribute("data-seg-act") || "";
      if (!segAct || seen.has(segAct)) return;
      seen.add(segAct);
      list.push({ key: segAct, label: `Segment ${segAct}` });
    });
    return list;
  }

  _syncTargetPicker(svgEl, hx) {
    const sel = this.querySelector("#posTargetSel");
    if (!sel) return;
    const targets = this._collectPanelTargets(svgEl);
    const curKey = this._labelKey(this._baseAct, this._selZone);
    sel.innerHTML = targets.length
      ? targets.map((t) => `<option value="${t.key}">${t.label}</option>`).join("")
      : `<option value="${curKey}">${curKey}</option>`;
    if (targets.some((t) => t.key === curKey)) {
      sel.value = curKey;
    }
    this._syncTargetInputs();
  }

  _syncTargetInputs() {
    const sel = this.querySelector("#posTargetSel");
    const lblInp = this.querySelector("#customLabelInp");
    const icoSel = this.querySelector("#customIconSel");
    const key = (sel && sel.value) || this._labelKey(this._baseAct, this._selZone);
    const lMap = this._labelMapForHex(this._selHex);
    const iMap = this._iconMapForHex(this._selHex);
    if (lblInp) lblInp.value = lMap[key] || "";
    if (icoSel) icoSel.value = iMap[key] || "";
  }

  _renderOverlayLabelsOnSvg(svgEl, hx) {
    if (!svgEl || !window.MiBoxerCatalog) return;
    let layer = svgEl.querySelector(".mbx-overlay-labels");
    if (!layer) {
      layer = document.createElementNS(MBX_SVG_NS, "g");
      layer.setAttribute("class", "mbx-overlay-labels");
      layer.style.pointerEvents = "none";
      svgEl.appendChild(layer);
    }
    layer.innerHTML = "";
    const labels = this._labelMapForHex(hx);
    const icons = this._iconMapForHex(hx);
    const isAcc = this._overlayTheme === "accessibility";
    const isHc = this._overlayTheme === "high_contrast" || isAcc;
    if (!isHc && Object.keys(labels).length === 0 && Object.keys(icons).length === 0) return;

    const placeBadge = (el, key, fallbackAct, fallbackZone) => {
      const customIcon = icons[key] || "";
      const customLbl = labels[key] || "";
      const autoLbl = (!customIcon && !customLbl && isAcc) ? window.MiBoxerCatalog.getAccessibilityLabel(fallbackAct, fallbackZone) : "";
      if (!customIcon && !customLbl && !autoLbl) return;

      const bb = (typeof el.getBBox === "function") ? el.getBBox() : null;
      if (!bb || bb.width <= 0 || bb.height <= 0) return;
      const cx = bb.x + bb.width / 2;
      const cy = bb.y + bb.height / 2;
      const displayStr = customIcon && customLbl ? `${customIcon} ${customLbl}` : (customIcon || customLbl || autoLbl);
      const fs = isAcc ? Math.min(8.5, Math.max(5.5, bb.height * 0.42)) : Math.min(6.8, Math.max(4.6, bb.height * 0.36));

      const pillW = Math.min(Math.max(bb.width + 2, displayStr.length * fs * 0.65 + 5), Math.max(bb.width + 14, 38));
      const pillH = fs + 3.6;
      const pill = document.createElementNS(MBX_SVG_NS, "rect");
      pill.setAttribute("x", (cx - pillW / 2).toFixed(1));
      pill.setAttribute("y", (cy - pillH / 2).toFixed(1));
      pill.setAttribute("width", pillW.toFixed(1));
      pill.setAttribute("height", pillH.toFixed(1));
      pill.setAttribute("rx", "2");
      pill.setAttribute("fill", (customIcon || customLbl) ? "#fef08a" : "#0f172a");
      pill.setAttribute("stroke", (customIcon || customLbl) ? "#ca8a04" : "#38bdf8");
      pill.setAttribute("stroke-width", "0.8");
      layer.appendChild(pill);

      const t = document.createElementNS(MBX_SVG_NS, "text");
      t.setAttribute("x", cx.toFixed(1));
      t.setAttribute("y", (cy + fs * 0.35).toFixed(1));
      t.setAttribute("text-anchor", "middle");
      t.setAttribute("font-size", fs.toFixed(1));
      t.setAttribute("font-weight", "800");
      t.setAttribute("fill", (customIcon || customLbl) ? "#111827" : "#ffffff");
      t.textContent = displayStr;
      layer.appendChild(t);
    };

    svgEl.querySelectorAll(".mbx-hit").forEach((el) => {
      const act = el.getAttribute("data-act") || "";
      if (!act || act === "hue" || act === "brightness" || act === "kelvin" || act === "color_temp" || act === "saturation") return;
      const zAttr = el.getAttribute("data-zone");
      placeBadge(el, this._labelKey(act, zAttr), act, zAttr);
    });

    svgEl.querySelectorAll(".mbx-seg-hit").forEach((el) => {
      const segAct = el.getAttribute("data-seg-act") || "";
      if (!segAct) return;
      placeBadge(el, segAct, segAct, null);
    });
  }


  _buildStencilSvg(rem, mod) {
    const hx = String((rem && rem.hex) || this._selHex || '0X125C').toUpperCase();
    const dims = window.MiBoxerCatalog.getPhysicalDims(mod);
    const svgEl = (this.querySelector('#faceplateBox') || {}).querySelector?.('svg') || null;
    const vb = svgEl ? (svgEl.getAttribute('viewBox') || '0 0 190 250') : '0 0 190 250';
    const labels = this._labelMapForHex(hx);
    const icons = this._iconMapForHex(hx);
    const isAcc = this._overlayTheme === 'accessibility';
    const [vx, vy, vw, vh] = vb.split(/[\s,]+/).map(Number);
    const x0 = vx || 0, y0 = vy || 0, w0 = vw || 190, h0 = vh || 250;
    const out = [`<rect x="${(x0+1.5).toFixed(1)}" y="${(y0+1.5).toFixed(1)}" width="${Math.max(10,w0-3).toFixed(1)}" height="${Math.max(10,h0-3).toFixed(1)}" rx="6" fill="#fff" stroke="#111827" stroke-width="1.4"/>`];
    if (svgEl) {
      const segs = Array.from(svgEl.querySelectorAll('.mbx-seg-hit'));
      const segActs = new Set(segs.map((el) => el.getAttribute('data-seg-act') || '').map((a) => a.startsWith('hue_seg_')?'hue':a.startsWith('bri_seg_')?'brightness':a.startsWith('cct_seg_')?'kelvin':a.startsWith('sat_seg_')?'saturation':'').filter(Boolean));
      svgEl.querySelectorAll('.mbx-hit').forEach((el) => {
        const act = el.getAttribute('data-act') || '';
        if (!act || segActs.has(act)) return;
        const zAttr = el.getAttribute('data-zone');
        const key = this._labelKey(act, zAttr);
        const bb = el.getBBox?.();
        if (!bb || bb.width <= 0 || bb.height <= 0) return;
        const cx = bb.x + bb.width / 2, cy = bb.y + bb.height / 2;
        out.push(act === 'hue' ? `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${(Math.max(bb.width,bb.height)/2).toFixed(1)}" fill="none" stroke="#111827" stroke-width="1.2" stroke-dasharray="3 2"/>` : `<rect x="${bb.x.toFixed(1)}" y="${bb.y.toFixed(1)}" width="${bb.width.toFixed(1)}" height="${bb.height.toFixed(1)}" rx="2.5" fill="none" stroke="#111827" stroke-width="1.1"/>`);
        const txt = (icons[key]||'') + (icons[key]&&labels[key]?' ':'') + (labels[key]||(isAcc?window.MiBoxerCatalog.getAccessibilityLabel(act,zAttr):''));
        if (txt) out.push(`<text x="${cx.toFixed(1)}" y="${(cy+2).toFixed(1)}" text-anchor="middle" font-size="5.5" font-weight="800" fill="#111827">${txt}</text>`);
      });
      segs.forEach((el) => {
        const sa = el.getAttribute('data-seg-act') || '';
        const bb = el.getBBox?.();
        if (!bb || bb.width <= 0 || bb.height <= 0) return;
        const d = el.getAttribute('d');
        out.push((el.tagName.toLowerCase()==='path'&&d) ? `<path d="${d}" fill="#f8fafc" stroke="#0f172a" stroke-width="1.4"/>` : `<rect x="${bb.x.toFixed(1)}" y="${bb.y.toFixed(1)}" width="${bb.width.toFixed(1)}" height="${bb.height.toFixed(1)}" rx="2" fill="#f8fafc" stroke="#0f172a" stroke-width="1.3"/>`);
        const txt = (icons[sa]||'') + (icons[sa]&&labels[sa]?' ':'') + (labels[sa]||sa.replace(/^(hue|bri|cct|sat)_seg_/, '#'));
        out.push(`<text x="${(bb.x+bb.width/2).toFixed(1)}" y="${(bb.y+bb.height/2+2).toFixed(1)}" text-anchor="middle" font-size="5.5" font-weight="800" fill="#0f172a">${txt}</text>`);
      });
    }
    return `<svg xmlns="http://www.w3.org/2000/svg" width="${dims.width_mm}mm" height="${dims.height_mm}mm" viewBox="${vb}" data-stencil="true" data-model="${mod.id}" data-hex="${hx}">${out.join('')}</svg>`;
  }
  _buildOneToOneSvg(rem, mod) {
    const dims = window.MiBoxerCatalog.getPhysicalDims(mod);
    const fpBox = this.querySelector("#faceplateBox");
    const svgEl = fpBox ? fpBox.querySelector("svg") : null;
    const vb = svgEl ? (svgEl.getAttribute("viewBox") || "0 0 190 250") : "0 0 190 250";
    const inner = svgEl ? svgEl.innerHTML : "";
    return `<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="${dims.width_mm}mm" height="${dims.height_mm}mm" viewBox="${vb}" data-model="${mod.id}" data-hex="${rem.hex}" data-material="${this._podMaterial}" data-theme="${this._overlayTheme}">
  ${inner}
</svg>`;
  }

  _buildPodOrderPayload(rem, mod) {
    const hx = String(rem.hex || "").toUpperCase();
    const dims = window.MiBoxerCatalog.getPhysicalDims(mod);
    return {
      schema: "milight_remote_studio.pod_order.v1",
      remote_hex: hx,
      remote_name: rem.name || mod.name,
      model_id: mod.id,
      layout: mod.layout,
      physical_dimensions_mm: dims,
      scale: "1:1",
      material: this._podMaterial,
      overlay_theme: this._overlayTheme,
      custom_labels: this._labelMapForHex(hx),
      custom_icons: this._iconMapForHex(hx),
      calibration: this._calibrations[hx] || null,
      svg_1to1: this._buildOneToOneSvg(rem, mod)
    };
  }

  async _downloadFile(filename, content, mime) {
    if (window.MiLightRemoteStudio && window.MiLightRemoteStudio.downloadTextFile) {
      await window.MiLightRemoteStudio.downloadTextFile(filename, content, mime);
      return;
    }
    const b64 = btoa(unescape(encodeURIComponent(String(content || ""))));
    const a = document.createElement("a");
    a.href = `data:application/octet-stream;base64,${b64}`;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => a.remove(), 4000);
  }

  _updateYaml() {
    const hex = (this._selHex || "0x125C").toLowerCase();
    const zone = this._selZone;
    const action = this._computedAction();
    const curRem = (this._remotes || []).find((r) => String(r.hex || "").toUpperCase() === String(this._selHex || "").toUpperCase()) || (this._remotes || [])[0];
    const kcBox = this.querySelector("#visKeycapBox");
    const vcTitle = this.querySelector("#visCtrlTitle");
    const vcHint = this.querySelector("#visCtrlHint");
    if (kcBox && vcTitle && window.MiBoxerCatalog) {
      const pads = (curRem && curRem.facia && curRem.facia.pads) || {};
      const padCfg = pads[this._baseAct] || pads[`btn_${this._baseAct}`] || pads[`zone_${zone}`] || {};
      const icoObj = padCfg.icon && window.MiBoxerCatalog.FACIA_ICONS ? window.MiBoxerCatalog.FACIA_ICONS[padCfg.icon] : null;
      const customLbl = (this._labelMapForHex(this._selHex)[this._baseAct]) || padCfg.label || this._baseAct.toUpperCase();
      kcBox.innerHTML = (icoObj && icoObj.svg)
        ? `<svg viewBox="0 0 24 24" width="24" height="24">${icoObj.svg}</svg><span style="font-size:11.5px;font-weight:800;margin-top:2px;max-width:52px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${customLbl}</span>`
        : `<span style="font-size:12px;font-weight:800;">${customLbl.slice(0, 6)}</span><span style="font-size:11.5px;opacity:0.75;">Z${zone}</span>`;
      vcTitle.textContent = `${curRem ? (curRem.name || curRem.hex) : hex.toUpperCase()} · Zone ${zone === 0 ? 'All' : zone} · ${customLbl} (${action})`;
      if (vcHint) {
        const mf = padCfg.multifunc && padCfg.multifunc.enabled ? ` · Multi-Function Step 1→${padCfg.multifunc.steps} + Hold OFF active` : '';
        vcHint.textContent = `Trigger event: event.milight_${hex}_zone_${zone} == "${action}"${mf}`;
      }
    }
    const entity = this.querySelector("#mapEntity")?.value || "light.example";
    const svc = this.querySelector("#mapService")?.value || "homeassistant.toggle";
    const alias = this.querySelector("#autoAlias")?.value.trim() || `MiBoxer ${hex.toUpperCase()} Z${zone} ${action} -> ${entity}`;
    const pre = this.querySelector("#yamlPreview");
    const specEl = this.querySelector("#podSpecsLine");
    if (specEl && window.MiBoxerCatalog) {
      const rem = this._remotes.find((r) => String(r.hex || "").toUpperCase() === (this._selHex || "").toUpperCase()) || this._remotes[0];
      const mod = this._resolveModel(rem);
      const d = window.MiBoxerCatalog.getPhysicalDims(mod);
      specEl.textContent = `Physical Size: ${d.width_mm} × ${d.height_mm} mm (${d.form_factor}) · Material: ${this._podMaterial} · Theme: ${this._overlayTheme}`;
    }
    if (pre) pre.textContent = [
      `alias: "${alias}"`,
      `triggers:`,
      `  - trigger: state`,
      `    entity_id: event.milight_${hex}_zone_${zone}`,
      `conditions:`,
      `  - condition: template`,
      `    value_template: "{{ state_attr(trigger.entity_id, 'event_type') == '${action}' }}"`,
      `actions:`,
      `  - action: ${svc}`,
      `    target:`,
      `      entity_id: ${entity}`,
      `mode: queued`
    ].join("\n");
  }

  async _loadRemotes() {
    const statusEl = this.querySelector("#status");
    try {
      if (!this._hass) return;
      try {
        this._calibrations = (await this._hass.callApi("GET", "milight_remote_studio/calibration")) || {};
      } catch (_) {}
      const data = await this._hass.callApi("GET", "milight_remote_studio/remotes");
      this._remotes = Array.isArray(data) ? data : (data.remotes || []);
      if (!this._remotes.length) {
        this._remotes = [{ hex: '0x125C', hex_id: '0x125C', name: 'FUT089 8-Zone Remote (Press any physical button to auto-detect ID)', model: 'FUT089', visual_model: 'FUT089', remote_type: 'fut089', zones: 8, num_zones: 8 }];
      }
      this._remotes = this._remotes.map((r) => Object.assign({}, r, { hex: String(r.hex || r.hex_id || ''), model: r.model || r.visual_model || 'FUT089', zones: r.zones || r.num_zones || 8 })).filter((r) => Boolean(r.hex));
      if (this._remotes.length && !this._remotes.some((r) => String(r.hex || '').toUpperCase() === String(this._selHex || '').toUpperCase())) {
        this._selHex = this._remotes[0].hex;
      }
      await this._mergeHubMetaIntoRemotes();
      if (window.MiBoxerCatalog && window.MiBoxerCatalog.getSamplePresetsForModel) {
        const C = window.MiBoxerCatalog;
        const sampleSpecs = [
                                        { hex: "0xSB81", base: "B8", idx: 0, name: "[Sample] B8 Hybrid Sliders", zones: 8 },
          { hex: "0xSB82", base: "B8", idx: 1, name: "[Sample] B8 8-Room Control", zones: 8 },
          { hex: "0xSB01", base: "B0", idx: 0, name: "[Sample] B0 Master Suite", zones: 1 },
          { hex: "0xSB41", base: "B4", idx: 1, name: "[Sample] B4 Apartment Suite", zones: 4 },
          { hex: "0xSB31", base: "B3", idx: 0, name: "[Sample] B3 Dual Sliders", zones: 4 }
        ];
        const existingHexes = new Set(this._remotes.map((r) => String(r.hex || "").toUpperCase()));
        sampleSpecs.forEach((sp) => {
          if (existingHexes.has(String(sp.hex || "").toUpperCase())) return;
          const presets = C.getSamplePresetsForModel(sp.base) || [];
          const pr = presets[sp.idx] || presets[0];
          if (!pr) return;
          this._remotes.push({
            hex: sp.hex,
            name: sp.name,
            model: sp.base,
            visual_model: sp.base,
            zones: sp.zones,
            facia: JSON.parse(JSON.stringify(pr.facia)),
            touch_zones: JSON.parse(JSON.stringify(pr.touch_zones)),
            isSampleCatalog: true
          });
        });
      }
      statusEl.textContent = `Synced ${this._remotes.length} remote(s) via ${data.source || "HA"} — drag faceplate or click 🎯 Calibrate Physical Finger Position!`;
      this._refreshStudioView();
    } catch (e) {
      statusEl.textContent = `Sync error: ${e.message}`;
    }
  }
}
if (!customElements.get("milight-remote-studio-panel")) customElements.define("milight-remote-studio-panel", MilightRemoteStudioPanel);


(function mlrsBindRecommendRemoteButton() {
  function attachRecBtn() {
    const btns = Array.from(document.querySelectorAll('button, a')).filter(el => /recommend\s+remote/i.test((el.textContent || '').trim()));
    btns.forEach(btn => {
      if (btn.dataset.mlrsRecBound === '1') return;
      btn.dataset.mlrsRecBound = '1';
      btn.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const Studio = window.MiLightRemoteStudio;
        if (!Studio || typeof Studio.openDeviceRecommenderWizard !== 'function') return;
        const devs = [];
        if (window.hass && window.hass.states) {
          Object.entries(window.hass.states).forEach(([eid, st]) => {
            const dom = eid.split('.')[0];
            if (['light', 'cover', 'fan', 'climate', 'media_player', 'scene', 'script', 'switch'].includes(dom)) {
              const attr = (st && st.attributes) || {};
              devs.push({
                entity_id: eid,
                name: attr.friendly_name || eid,
                domain: dom,
                dimmable: dom === 'light'
              });
            }
          });
        }
        Studio.openDeviceRecommenderWizard({
          devices: devs,
          onSaveCustomModel: async (saveRes, suggestedBindings) => {
            if (typeof window.syncRemotesNow === 'function') {
              await window.syncRemotesNow();
            } else if (typeof window.refreshRemotes === 'function') {
              await window.refreshRemotes();
            }
            if (saveRes && saveRes.customModel && suggestedBindings && window.hass && window.hass.callService) {
              try {
                await window.hass.callService('milight_remote_studio', 'sync_remote_config', {
                  hex: saveRes.customModel.id,
                  name: saveRes.customModel.name,
                  suggested_bindings: suggestedBindings
                });
              } catch (_) {}
            }
          }
        });
      }, true);
    });
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', attachRecBtn);
  } else {
    attachRecBtn();
  }
  setInterval(attachRecBtn, 1200);
})();
;(function mlrsHaShadowSwatchV7() {
  if (typeof customElements === "undefined") return;
  const cssTxt = "\n  /* [MLRS_SWATCH_SINGLE_ROW_AND_CARD_GRID_V8]\n     - 31x31px touch targets (>=30px audit rule) with crisp 21px inner color circles\n     - Full-width swatch row + clean Night chip alignment so Night NEVER collides on 1024x768!\n     - Roomy 2-column zone grid up to 1140px so tablet cards never feel squeezed */\n  .ha-lt-foot {\n    display: flex !important;\n    flex-direction: row !important;\n    flex-wrap: wrap !important;\n    align-items: center !important;\n    justify-content: space-between !important;\n    gap: 6px 8px !important;\n    margin-top: 6px !important;\n  }\n  .ha-micro-swatches {\n    display: flex !important;\n    flex-direction: row !important;\n    flex-wrap: nowrap !important;\n    align-items: center !important;\n    justify-content: flex-start !important;\n    gap: 2px !important;\n    max-width: 100% !important;\n    flex: 0 0 auto !important;\n  }\n  button.ha-sw-dot, .ha-sw-dot {\n    position: relative !important;\n    width: 31px !important;\n    height: 31px !important;\n    min-width: 31px !important;\n    min-height: 31px !important;\n    max-width: 31px !important;\n    max-height: 31px !important;\n    padding: 4.5px !important;\n    margin: 0 !important;\n    border-radius: 999px !important;\n    background-clip: content-box !important;\n    flex: 0 0 31px !important;\n    box-sizing: border-box !important;\n  }\n  button.ha-night-chip, .ha-night-chip {\n    position: static !important;\n    margin-left: auto !important;\n    min-height: 31px !important;\n    flex-shrink: 0 !important;\n  }\n  @media (min-width: 640px) and (max-width: 1140px) {\n    #hbLightZonesGrid, .ha-lights-grid, .ha-zone-grid {\n      grid-template-columns: repeat(2, minmax(0, 1fr)) !important;\n    }\n  }\n  @media (max-width: 639px) {\n    #hbLightZonesGrid, .ha-lights-grid, .ha-zone-grid {\n      grid-template-columns: 1fr !important;\n    }\n  }\n";
  setInterval(() => {
    const host = document.querySelector("milight-remote-studio-panel");
    const sr = (host && host.shadowRoot) || host;
    if (sr && !sr.querySelector("#mlrs-ha-shadow-swatch-v8")) {
      const old = sr.querySelector("#mlrs-ha-shadow-swatch-v7"); if (old) old.remove();
      const st = document.createElement("style");
      st.id = "mlrs-ha-shadow-swatch-v8";
      st.textContent = cssTxt;
      sr.appendChild(st);
    }
  }, 250);
})();

;(function mlrsHaLandscapeTopbarV10() {
  if (typeof customElements === 'undefined') return;
  const cssTxt = "\n  /* [MLRS_HA_LANDSCAPE_TOPBAR_AND_SHWB_V10]\n     Single-row 44px HA Workspace Nav on short landscape (<=540px height) + ShadowRoot V10 workbench! */\n  @media (max-height: 540px) {\n    .ha-ws-bar {\n      display: flex !important;\n      flex-direction: row !important;\n      flex-wrap: nowrap !important;\n      align-items: center !important;\n      justify-content: space-between !important;\n      padding: 4px 10px !important;\n      gap: 6px !important;\n      margin-bottom: 6px !important;\n    }\n    .ha-ws-left, .ha-ws-right {\n      display: inline-flex !important;\n      flex-wrap: nowrap !important;\n      align-items: center !important;\n      gap: 6px !important;\n      width: auto !important;\n    }\n    #haBrandTitle, #haTopGuideBtn, #haHubTelemStrip {\n      display: none !important;\n    }\n    .ha-ws-seg {\n      display: inline-flex !important;\n      flex-wrap: nowrap !important;\n      padding: 2px !important;\n      gap: 2px !important;\n    }\n    .ha-ws-tab {\n      min-height: 32px !important;\n      padding: 3px 9px !important;\n      font-size: 11.5px !important;\n      white-space: nowrap !important;\n    }\n  }\n";
  setInterval(() => {
    const host = document.querySelector('milight-remote-studio-panel');
    const sr = (host && host.shadowRoot) || host;
    if (sr && !(sr.querySelector && sr.querySelector('#mlrs-ha-landscape-v10'))) {
      const st = document.createElement('style');
      st.id = 'mlrs-ha-landscape-v10';
      st.textContent = cssTxt;
      sr.appendChild(st);
    }
  }, 250);
})();
