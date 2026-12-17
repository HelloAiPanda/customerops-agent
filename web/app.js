/* ==========================================================================
   CX Sentinel · front-end controller
   Plain browser JavaScript. No framework, no build step, no external calls.
   ========================================================================== */
(function () {
  "use strict";

  /* ---------------------------------------------------------------- state */

  const state = {
    health: null,
    samples: [],
    selected: new Set(),
    uploads: [],
    result: null,
    tools: null,
    evalResult: null,
    evalLoading: false,
    running: false,
    uploadPending: false,
    filter: { severity: "all", category: "all", query: "" },
    evidenceIndex: new Map(),
    drawerTimer: null,
    modalTimer: null,
    toastTimer: null,
    modalOpen: false,
    drawerOpen: false,
  };

  const SEVERITY = { critical: "严重", high: "高", medium: "中", low: "低" };
  const CATEGORY = {
    product_safety: "产品安全",
    legal_escalation: "舆情 / 监管升级",
    privacy_leak: "个人信息泄露",
    process_violation: "流程违规 / 隐瞒",
    unauthorized_commitment: "越权承诺",
    sla_breach: "服务时效",
    churn_risk: "高价值客户流失",
    refund_delay: "退款积压",
    sentiment_spike: "负面情绪升温",
    promotion_gap: "活动履约缺口",
    service_capacity: "服务产能不足",
  };
  const TRACE_TYPE = {
    run_start: "启动",
    decision: "规划",
    tool_start: "调用",
    tool_end: "完成",
    tool_retry: "重试",
    tool_error: "失败",
    run_end: "结束",
  };
  const RECORD_LABEL = {
    ticket_id: "工单号",
    level: "客户等级",
    status: "状态",
    first_response_min: "首响(分)",
    resolve_hours: "解决(h)",
    satisfaction: "满意度",
    customer_id: "客户 ID",
    customer_name: "客户",
    created_at: "创建时间",
    category: "问题类型",
  };
  const RUNNING_STAGES = [
    "读取文件并识别编码",
    "解析工单 / 会话 / 文档结构",
    "Planner 规划 Skill 调用顺序",
    "执行指标计算与风险规则",
    "逐字校验证据与数值",
    "生成报告、待办与轨迹",
  ];

  /* ---------------------------------------------------------------- helpers */

  const $ = (id) => document.getElementById(id);
  const $$ = (selector, root) => Array.from((root || document).querySelectorAll(selector));
  const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = (value) => String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ESC_MAP[ch]);
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const clampPct = (value) => Math.max(0, Math.min(100, Math.round(Number(value) || 0)));
  const fmtBytes = (bytes) => {
    const n = Number(bytes) || 0;
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    return (n / 1024 / 1024).toFixed(1) + " MB";
  };
  const categoryLabel = (risk) =>
    (risk && risk.metrics && risk.metrics.label) || CATEGORY[(risk && risk.category) || ""] || (risk && risk.category) || "未分类";
  const severityLabel = (value) => SEVERITY[value] || value || "—";

  async function api(path, options) {
    let res;
    try {
      res = await fetch(path, Object.assign({ headers: { Accept: "application/json" } }, options || {}));
    } catch (err) {
      throw new Error("无法连接本地服务，请确认 python -m app.cli serve 正在运行。");
    }
    const type = res.headers.get("content-type") || "";
    let data = null;
    if (type.indexOf("application/json") >= 0) {
      try {
        data = await res.json();
      } catch (err) {
        data = null;
      }
    } else {
      try {
        data = await res.text();
      } catch (err) {
        data = null;
      }
    }
    if (!res.ok) {
      const message =
        data && typeof data === "object"
          ? data.detail || data.error
          : typeof data === "string" && data.trim()
            ? data.trim().slice(0, 180)
            : "";
      throw new Error(message || "请求失败（HTTP " + res.status + "）");
    }
    return data;
  }

  function toast(message, tone) {
    const el = $("toast");
    if (!el) return;
    clearTimeout(state.toastTimer);
    el.textContent = message;
    el.className = "toast show" + (tone ? " " + tone : "");
    el.hidden = false;
    state.toastTimer = setTimeout(() => {
      el.classList.remove("show");
      setTimeout(() => {
        el.hidden = true;
      }, 220);
    }, 3400);
  }

  async function copyText(text, label) {
    if (!text) {
      toast("没有可复制的内容", "warn");
      return;
    }
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const area = document.createElement("textarea");
        area.value = text;
        area.setAttribute("readonly", "");
        area.style.position = "fixed";
        area.style.left = "-9999px";
        document.body.appendChild(area);
        area.select();
        document.execCommand("copy");
        document.body.removeChild(area);
      }
      toast((label || "内容") + "已复制", "ok");
    } catch (err) {
      toast("复制失败，请手动选择文本", "error");
    }
  }

  /* ---------------------------------------------------------------- markdown */

  function inlineMd(text) {
    const codes = [];
    let value = esc(text);
    value = value.replace(/`([^`]+)`/g, function (_, code) {
      codes.push(code);
      return "\u0000" + (codes.length - 1) + "\u0000";
    });
    value = value.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    value = value.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
    value = value.replace(
      /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
    );
    value = value.replace(/\u0000(\d+)\u0000/g, function (_, index) {
      return "<code>" + codes[Number(index)] + "</code>";
    });
    return value;
  }

  function splitTableRow(line) {
    let text = line.trim();
    if (text.charAt(0) === "|") text = text.slice(1);
    if (text.charAt(text.length - 1) === "|") text = text.slice(0, -1);
    return text.split("|").map((cell) => cell.trim());
  }

  function isTableSeparator(line) {
    if (!line || line.indexOf("|") < 0) return false;
    const cleaned = line.replace(/\|/g, "").replace(/[\s:-]/g, "");
    return cleaned === "" && line.indexOf("-") >= 0;
  }

  function renderListItems(items) {
    let i = 0;
    function parse(indent) {
      const tag = items[i].ordered ? "ol" : "ul";
      let out = "<" + tag + ">";
      while (i < items.length && items[i].indent >= indent) {
        if (items[i].indent > indent) {
          out += parse(items[i].indent);
          continue;
        }
        const item = items[i];
        i += 1;
        let inner = inlineMd(item.text);
        if (i < items.length && items[i].indent > indent) {
          inner += parse(items[i].indent);
        }
        out += "<li>" + inner + "</li>";
      }
      return out + "</" + tag + ">";
    }
    if (!items.length) return "";
    return parse(items[0].indent);
  }

  function mdToHtml(markdown) {
    const lines = String(markdown || "").replace(/\r\n?/g, "\n").split("\n");
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) {
        i += 1;
        continue;
      }

      if (/^\s*-{3,}\s*$/.test(line) || /^\s*\*{3,}\s*$/.test(line)) {
        out.push("<hr />");
        i += 1;
        continue;
      }

      const heading = /^(#{1,6})\s+(.*)$/.exec(line);
      if (heading) {
        const level = heading[1].length;
        out.push("<h" + level + ">" + inlineMd(heading[2].trim()) + "</h" + level + ">");
        i += 1;
        continue;
      }

      if (/^\s*>\s?/.test(line)) {
        const quote = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          quote.push(lines[i].replace(/^\s*>\s?/, ""));
          i += 1;
        }
        const paras = [];
        let current = [];
        quote.forEach((row) => {
          if (!row.trim()) {
            if (current.length) {
              paras.push(current.join(" "));
              current = [];
            }
          } else {
            current.push(row);
          }
        });
        if (current.length) paras.push(current.join(" "));
        out.push(
          "<blockquote>" +
            (paras.length ? paras.map((p) => "<p>" + inlineMd(p) + "</p>").join("") : "") +
            "</blockquote>"
        );
        continue;
      }

      if (line.trim().charAt(0) === "|" && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
        const head = splitTableRow(line);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].trim().charAt(0) === "|") {
          rows.push(splitTableRow(lines[i]));
          i += 1;
        }
        out.push(
          '<div class="table-wrap"><table><thead><tr>' +
            head.map((cell) => "<th>" + inlineMd(cell) + "</th>").join("") +
            "</tr></thead><tbody>" +
            rows
              .map(
                (row) =>
                  "<tr>" +
                  head
                    .map((_, index) => "<td>" + inlineMd(row[index] == null ? "" : row[index]) + "</td>")
                    .join("") +
                  "</tr>"
              )
              .join("") +
            "</tbody></table></div>"
        );
        continue;
      }

      const listMatch = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/.exec(line);
      if (listMatch) {
        const items = [];
        while (i < lines.length) {
          const match = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/.exec(lines[i]);
          if (!match) break;
          items.push({
            indent: Math.floor(match[1].replace(/\t/g, "  ").length / 2),
            ordered: /\d/.test(match[2]),
            text: match[3],
          });
          i += 1;
        }
        out.push(renderListItems(items));
        continue;
      }

      const paragraph = [line.trim()];
      i += 1;
      while (i < lines.length) {
        const next = lines[i];
        if (
          !next.trim() ||
          /^(#{1,6})\s+/.test(next) ||
          /^\s*>\s?/.test(next) ||
          /^\s*-{3,}\s*$/.test(next) ||
          /^(\s*)([-*+]|\d+[.)])\s+/.test(next) ||
          (next.trim().charAt(0) === "|" && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
        ) {
          break;
        }
        paragraph.push(next.trim());
        i += 1;
      }
      out.push("<p>" + inlineMd(paragraph.join(" ")) + "</p>");
    }
    return out.join("");
  }

  /* ---------------------------------------------------------------- health, samples, tools */

  async function loadHealth() {
    const pill = $("modePill");
    try {
      const health = await api("/api/health");
      state.health = health;
      const span = pill.querySelector("span");
      if (span) span.textContent = health.llm_enabled ? "LLM 增强" : "规则引擎";
      pill.classList.toggle("llm", !!health.llm_enabled);
      const toggle = $("llmToggle");
      const hint = $("llmHint");
      if (!health.llm_enabled) {
        toggle.disabled = true;
        toggle.checked = false;
        hint.textContent = "未配置 Key，本次使用确定性规则引擎";
      } else {
        toggle.disabled = false;
        toggle.checked = true;
        hint.textContent = "已检测到 Key：仅用于候选抽取，仍需逐字校验";
      }
    } catch (err) {
      const span = pill.querySelector("span");
      if (span) span.textContent = "服务未连接";
      pill.classList.remove("llm");
      toast(err.message, "error");
    }
  }

  async function loadSamples() {
    try {
      const data = await api("/api/samples");
      state.samples = Array.isArray(data.samples) ? data.samples : [];
      state.selected = new Set(state.samples.filter((s) => s.group === "demo").map((s) => s.path));
      renderSamples();
      updateRunButton();
    } catch (err) {
      $("sampleList").innerHTML = '<div class="list-empty">示例资料加载失败：' + esc(err.message) + "</div>";
    }
  }

  function renderSamples() {
    const root = $("sampleList");
    if (!state.samples.length) {
      root.innerHTML = '<div class="list-empty">没有找到示例资料，可直接拖入文件。</div>';
      return;
    }
    const groups = [
      { key: "demo", title: "演示资料", note: "含风险样本" },
      { key: "clean", title: "干净对照", note: "零风险验证" },
    ];
    const known = new Set(groups.map((g) => g.key));
    state.samples.forEach((sample) => {
      if (!known.has(sample.group)) {
        known.add(sample.group);
        groups.push({ key: sample.group, title: sample.group, note: "" });
      }
    });
    root.innerHTML = groups
      .map((group) => {
        const files = state.samples.filter((sample) => sample.group === group.key);
        if (!files.length) return "";
        return (
          '<div class="sample-group">' +
          '<div class="sample-group-title">' +
          esc(group.title) +
          "<span>" +
          esc(files.length + " 份" + (group.note ? " · " + group.note : "")) +
          "</span></div>" +
          '<div class="sample-list">' +
          files
            .map((sample) => {
              const selected = state.selected.has(sample.path);
              const ext = (sample.ext || "").toLowerCase();
              return (
                '<label class="sample-item' +
                (selected ? " selected" : "") +
                '" title="' +
                esc(sample.path) +
                '">' +
                '<input type="checkbox" value="' +
                esc(sample.path) +
                '"' +
                (selected ? " checked" : "") +
                " />" +
                '<span class="check">✓</span>' +
                '<span class="sample-name">' +
                esc(sample.name) +
                "</span>" +
                '<span class="ext' +
                (ext === "pdf" ? " bad" : "") +
                '">' +
                esc(ext || "?") +
                "</span>" +
                "</label>"
              );
            })
            .join("") +
          "</div></div>"
        );
      })
      .join("");
  }

  function selectSamples(predicate) {
    state.samples.forEach((sample) => {
      if (predicate(sample)) state.selected.add(sample.path);
    });
    renderSamples();
    updateRunButton();
  }

  function clearSampleSelection() {
    state.selected.clear();
    renderSamples();
    updateRunButton();
  }

  function updateRunButton() {
    const count = state.selected.size + state.uploads.length;
    const first = $("runBtn").firstElementChild;
    if (first) {
      first.textContent = state.running
        ? "分析中…"
        : count
          ? "开始分析 · " + count + " 份资料"
          : "开始分析";
    }
    $("runBtn").disabled = state.running;
  }

  async function loadTools() {
    try {
      const data = await api("/api/tools");
      state.tools = Array.isArray(data.tools) ? data.tools : [];
      $("toolCount").textContent = String(state.tools.length);
      $("toolMini").innerHTML = state.tools
        .map(
          (tool) =>
            '<div class="tool-row" title="' +
            esc(tool.description || "") +
            '"><span class="tool-dot"></span><b>' +
            esc(tool.title || tool.name) +
            "</b><code>" +
            esc(tool.name) +
            "</code></div>"
        )
        .join("");
    } catch (err) {
      $("toolCount").textContent = "—";
      $("toolMini").innerHTML = '<div class="list-empty">工具目录加载失败</div>';
    }
  }

  /* ---------------------------------------------------------------- upload */

  async function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    if (state.uploadPending) {
      toast("上一批文件还在上传", "warn");
      return;
    }
    const tooBig = files.find((file) => file.size > 8 * 1024 * 1024);
    if (tooBig) {
      toast(tooBig.name + " 超过 8MB 限制", "error");
      return;
    }
    const form = new FormData();
    files.forEach((file) => form.append("files", file, file.name));
    const zone = $("dropzone");
    state.uploadPending = true;
    zone.classList.add("uploading");
    try {
      const data = await api("/api/upload", { method: "POST", body: form });
      const added = (data.files || []).map((file) => Object.assign({}, file, { upload_id: data.upload_id }));
      state.uploads.push.apply(state.uploads, added);
      renderUploads();
      updateRunButton();
      toast("已接入 " + added.length + " 个文件", "ok");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      state.uploadPending = false;
      zone.classList.remove("uploading");
      $("fileInput").value = "";
    }
  }

  function renderUploads() {
    const root = $("uploadList");
    root.innerHTML = state.uploads
      .map(
        (file) =>
          '<div class="upload-chip">' +
          '<span class="up-name" title="' +
          esc(file.name) +
          '">' +
          esc(file.name) +
          "</span>" +
          '<span class="up-size">' +
          esc(fmtBytes(file.size)) +
          "</span>" +
          '<button type="button" data-upload-path="' +
          esc(file.path) +
          '" aria-label="移除 ' +
          esc(file.name) +
          '">×</button>' +
          "</div>"
      )
      .join("");
  }

  /* ---------------------------------------------------------------- analysis */

  function startRunningAnimation() {
    $("emptyState").hidden = true;
    $("result").hidden = true;
    $("runningState").hidden = false;
    $("runningId").textContent = "AGENT · PLANNING";
    $("runningSteps").innerHTML = RUNNING_STAGES.map(
      (stage) => '<div class="running-step">' + esc(stage) + "</div>"
    ).join("");
    $("runningText").textContent = RUNNING_STAGES[0];
    let index = 0;
    const rows = $$(".running-step", $("runningSteps"));
    const tick = () => {
      rows.forEach((row, i) => {
        row.classList.toggle("active", i === index);
        row.classList.toggle("done", i < index);
      });
      if (index < RUNNING_STAGES.length) {
        $("runningText").textContent = RUNNING_STAGES[index];
        index += 1;
      }
    };
    tick();
    const timer = setInterval(tick, 190);
    return () => {
      clearInterval(timer);
      rows.forEach((row) => {
        row.classList.remove("active");
        row.classList.add("done");
      });
      $("runningText").textContent = "整理报告与待办…";
    };
  }

  function stopRunning() {
    state.running = false;
    $("runningState").hidden = true;
    updateRunButton();
  }

  async function runAnalysis() {
    if (state.running) return;
    if (state.uploadPending) {
      toast("文件还在上传，请稍候", "warn");
      return;
    }
    const files = Array.from(state.selected).concat(state.uploads.map((file) => file.path));
    if (!files.length) {
      toast("请选择示例资料或上传文件", "warn");
      return;
    }
    state.running = true;
    updateRunButton();
    const finishAnimation = startRunningAnimation();
    const started = performance.now();
    try {
      const payload = await api("/api/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({
          files: files,
          use_llm: !!$("llmToggle").checked,
          fault_injection: $("faultToggle").checked ? ["policy_check:timeout_once"] : [],
        }),
      });
      const remaining = 1200 - (performance.now() - started);
      if (remaining > 0) await wait(remaining);
      finishAnimation();
      await wait(120);
      stopRunning();
      renderResult(payload);
      if ($("faultToggle").checked) {
        toast("已注入政策检索首次超时，可在运行轨迹查看重试。", "warn");
      }
    } catch (err) {
      finishAnimation();
      $("runningText").textContent = "分析未完成，正在还原工作台…";
      await wait(200);
      stopRunning();
      $("emptyState").hidden = false;
      $("result").hidden = true;
      toast(err.message, "error");
    }
  }

  function kpiCard(label, value, small, detail, tone) {
    return (
      '<div class="kpi' +
      (tone ? " " + tone : "") +
      '">' +
      '<div class="kpi-label"><span>' +
      esc(label) +
      "</span><i></i></div>" +
      '<div class="kpi-value">' +
      esc(value) +
      (small ? "<small>" + esc(small) + "</small>" : "") +
      "</div>" +
      '<div class="kpi-detail" title="' +
      esc(detail) +
      '">' +
      esc(detail) +
      "</div></div>"
    );
  }

  function renderResult(payload) {
    state.result = payload;
    const m = payload.metrics || {};
    const v = payload.verification || {};
    const t = (payload.insights && payload.insights.tickets) || {};
    const sources = payload.sources || [];
    const okFiles = sources.filter((source) => source.status === "ok").length;
    const errorFiles = sources.filter((source) => source.status === "error").length;
    const issues = (payload.data_issues || []).filter(
      (item) => item.level === "error" || item.level === "warn"
    ).length;
    const coverage = clampPct((v.citation_coverage != null ? v.citation_coverage : m.citation_coverage || 0) * 100);
    const critical = Number((payload.risk_counts && payload.risk_counts.critical) || m.risk_critical || 0);
    const high = Number((payload.risk_counts && payload.risk_counts.high) || m.risk_high || 0);
    const medium = Number((payload.risk_counts && payload.risk_counts.medium) || m.risk_medium || 0);
    const firstRate = Number(m.first_response_rate != null ? m.first_response_rate : t.first_response_rate || 0);
    const resolveRate = Number(m.resolution_rate != null ? m.resolution_rate : t.resolution_rate || 0);
    const avgSat = Number(m.avg_satisfaction != null ? m.avg_satisfaction : t.avg_satisfaction || 0);

    $("resultRunId").textContent = "RUN " + payload.run_id;
    $("resultAsOf").textContent = "数据基准 " + (payload.as_of || "无时间字段");
    $("resultMode").textContent = payload.mode === "llm" ? "LLM + 规则校验" : "规则引擎";
    $("resultDuration").textContent =
      (m.duration_ms != null ? m.duration_ms + " ms" : "—") +
      " · " +
      (m.step_count != null ? m.step_count : (payload.plan || []).length) +
      " 步" +
      (payload.degraded ? " · 降级" : "");

    const oldNotice = $("result").querySelector(".result-notice");
    if (oldNotice) oldNotice.remove();
    const notices = [];
    if (payload.degraded) notices.push("本次运行存在工具降级，结果仍可用，但请在运行轨迹中确认失败原因。");
    if (issues) notices.push("发现 " + issues + " 条数据质量提示；坏文件或坏行没有中断整批分析。");
    (payload.warnings || []).slice(0, 2).forEach((warning) => notices.push(warning));
    if (payload.llm_audit && payload.llm_audit.fallback) {
      notices.push("LLM 已降级：" + payload.llm_audit.fallback);
    }
    if (notices.length) {
      const notice = document.createElement("div");
      notice.className = "result-notice";
      notice.innerHTML =
        "<b>运行提示</b><span>" + notices.map((item) => esc(item)).join("　·　") + "</span>";
      $("result").insertBefore(notice, $("kpiGrid"));
    }

    $("kpiGrid").innerHTML = [
      kpiCard(
        "有效资料",
        String(okFiles),
        "/ " + sources.length,
        errorFiles ? errorFiles + " 个解析失败 · " + issues + " 条质量提示" : "全部资料已解析 · " + issues + " 条质量提示",
        okFiles === sources.length && !errorFiles ? "ok" : ""
      ),
      kpiCard(
        "工单 / 消息",
        String(m.ticket_total || 0),
        "张",
        (m.message_total || 0) + " 条会话消息 · " + ((payload.insights && payload.insights.policy && payload.insights.policy.clauses) || 0) + " 条政策条款",
        ""
      ),
      kpiCard(
        "风险",
        String((payload.risks || []).length),
        "项",
        "严重 " + critical + " · 高 " + high + " · 中 " + medium,
        critical ? "critical" : "ok"
      ),
      kpiCard(
        "待办",
        String((payload.todos || []).length),
        "项",
        "P0 " + (m.todo_p0 || 0) + " · 人工复核 " + (m.human_review || 0),
        Number(m.todo_p0 || 0) ? "accent" : ""
      ),
      kpiCard(
        "引用覆盖率",
        coverage + "%",
        "",
        "证据 " + (v.evidence_valid || 0) + "/" + (v.evidence_total || 0) + " · 驳回 " + (v.rejected_count || 0),
        coverage >= 100 ? "ok" : "critical"
      ),
      kpiCard(
        "首响达标率",
        firstRate + "%",
        "",
        "解决达标 " + resolveRate + "% · 平均满意度 " + avgSat + "/5",
        firstRate >= 90 ? "ok" : "accent"
      ),
    ].join("");

    $("riskTabCount").textContent = String((payload.risks || []).length);
    $("todoTabCount").textContent = String((payload.todos || []).length);

    state.filter = { severity: "all", category: "all", query: "" };
    $$("#severityFilters .chip").forEach((chip) => {
      chip.classList.toggle("active", chip.dataset.sev === "all");
    });
    $("riskSearch").value = "";
    populateCategoryFilter(payload.risks || []);
    renderRisks();
    renderTodos(payload.todos || []);
    renderEvidence(payload);
    $("reportMarkdown").innerHTML = mdToHtml(payload.report_markdown || "");
    renderTrace(payload);
    $("jsonView").textContent = JSON.stringify(payload, null, 2);

    $("result").hidden = false;
    $("emptyState").hidden = true;
    setActiveTab("risks");
    if (window.matchMedia("(max-width: 1000px)").matches) {
      setTimeout(() => {
        $("result").scrollIntoView({ behavior: "smooth", block: "start" });
      }, 90);
    }
  }

  function populateCategoryFilter(risks) {
    const seen = [];
    risks.forEach((risk) => {
      if (seen.indexOf(risk.category) < 0) seen.push(risk.category);
    });
    $("categoryFilter").innerHTML =
      '<option value="all">全部类别</option>' +
      seen
        .map((category) => {
          const sample = risks.find((risk) => risk.category === category);
          return '<option value="' + esc(category) + '">' + esc(categoryLabel(sample)) + "</option>";
        })
        .join("");
  }

  /* ---------------------------------------------------------------- risks */

  function renderRisks() {
    if (!state.result) return;
    const risks = state.result.risks || [];
    const query = state.filter.query.trim().toLowerCase();
    const filtered = risks.filter((risk) => {
      if (state.filter.severity !== "all" && risk.severity !== state.filter.severity) return false;
      if (state.filter.category !== "all" && risk.category !== state.filter.category) return false;
      if (!query) return true;
      const haystack = [
        risk.id,
        risk.title,
        risk.summary,
        risk.impact,
        risk.recommendation,
        risk.category,
        risk.rule_id,
        categoryLabel(risk),
        (risk.evidence || []).map((ev) => ev.quote + " " + ev.file + " " + (ev.label || "")).join(" "),
        (risk.policy_basis || []).map((ev) => ev.quote + " " + ev.file).join(" "),
      ]
        .join(" ")
        .toLowerCase();
      return haystack.indexOf(query) >= 0;
    });

    if (!filtered.length) {
      $("riskList").innerHTML =
        '<div class="list-empty">没有符合当前筛选条件的风险。试试清空搜索或切换类别。</div>';
      return;
    }
    $("riskList").innerHTML = filtered
      .map((risk) => {
        const evidence = risk.evidence || [];
        const first = evidence[0];
        return (
          '<article class="risk-card sev-' +
          esc(risk.severity) +
          '" data-risk-id="' +
          esc(risk.id) +
          '" tabindex="0" role="button" aria-label="查看 ' +
          esc(risk.title) +
          ' 的证据链">' +
          '<div class="risk-top">' +
          '<span class="sev-pill">' +
          esc(severityLabel(risk.severity)) +
          "</span>" +
          '<span class="cat-pill">' +
          esc(categoryLabel(risk)) +
          "</span>" +
          '<span class="risk-id">' +
          esc(risk.id + " · " + risk.rule_id) +
          "</span>" +
          '<span class="risk-score">风险分 <b>' +
          esc(risk.score) +
          "</b> · 置信度 " +
          esc(clampPct((risk.confidence || 0) * 100)) +
          "%</span>" +
          "</div>" +
          '<h3 class="risk-title">' +
          esc(risk.title) +
          "</h3>" +
          '<p class="risk-summary">' +
          esc(risk.summary) +
          "</p>" +
          '<div class="risk-foot">' +
          "<span>" +
          evidence.length +
          " 条" +
          (risk.policy_basis && risk.policy_basis.length ? " · 政策依据 " + risk.policy_basis.length : "") +
          "</span>" +
          (first
            ? '<span class="risk-quote"><b>“</b><span>' +
              esc(first.quote || first.label || "") +
              "</span></span>"
            : "<span>无引用</span>") +
          '<span class="risk-open">证据链</span>' +
          "</div></article>"
        );
      })
      .join("");
  }

  function renderTodos(todos) {
    if (!todos.length) {
      $("todoSummary").innerHTML = "";
      $("todoList").innerHTML = '<div class="list-empty">本次没有生成待办。</div>';
      return;
    }
    const p0 = todos.filter((todo) => todo.priority === "P0").length;
    const p1 = todos.filter((todo) => todo.priority === "P1").length;
    const human = todos.filter((todo) => todo.human_required).length;
    $("todoSummary").innerHTML = [
      '<span class="summary-chip"><b>' + todos.length + "</b> 全部待办</span>",
      '<span class="summary-chip p0"><b>' + p0 + "</b> P0</span>",
      '<span class="summary-chip"><b>' + p1 + "</b> P1</span>",
      '<span class="summary-chip"><b>' + human + "</b> 需人工复核</span>",
    ].join("");

    $("todoList").innerHTML = todos
      .map(
        (todo) =>
          '<article class="todo-card">' +
          '<div class="todo-head">' +
          '<span class="prio ' +
          esc(todo.priority) +
          '">' +
          esc(todo.priority) +
          "</span>" +
          '<h3 class="todo-title">' +
          esc(todo.title) +
          "</h3>" +
          '<span class="todo-status">' +
          esc(todo.status || "待处理") +
          "</span>" +
          "</div>" +
          '<div class="todo-meta"><span>责任人 <b>' +
          esc(todo.owner) +
          "</b></span><span>截止 <b>" +
          esc(todo.due_at || "—") +
          "</b></span><span>编号 <b>" +
          esc(todo.id) +
          "</b></span>" +
          (todo.risk_ids || [])
            .map(
              (id) =>
                '<button type="button" class="todo-risk" data-risk-id="' +
                esc(id) +
                '">' +
                esc(id) +
                "</button>"
            )
            .join("") +
          "</div>" +
          '<div class="todo-body">' +
          '<div class="todo-col"><h4>执行步骤</h4><ol>' +
          (todo.steps || []).map((step) => "<li>" + esc(step) + "</li>").join("") +
          "</ol></div>" +
          '<div class="todo-col"><h4>验收标准</h4><ul>' +
          (todo.acceptance || []).map((item) => "<li>" + esc(item) + "</li>").join("") +
          "</ul></div></div>" +
          (todo.human_required ? '<span class="human-flag">◆ 对外执行前必须人工复核</span>' : "") +
          "</article>"
      )
      .join("");
  }

  /* ---------------------------------------------------------------- evidence */

  function renderEvidence(payload) {
    const map = new Map();
    (payload.risks || []).forEach((risk) => {
      (risk.evidence || []).forEach((ev) => addEvidence(map, ev, risk, false));
      (risk.policy_basis || []).forEach((ev) => addEvidence(map, ev, risk, true));
    });
    const items = Array.from(map.values()).sort((a, b) => {
      if (a.file !== b.file) return a.file.localeCompare(b.file, "zh-CN");
      return a.line - b.line;
    });
    state.evidenceIndex = new Map();
    items.forEach((item, index) => {
      item.key = "EV-" + index;
      state.evidenceIndex.set(item.key, item);
    });

    const v = payload.verification || {};
    $("evidenceStats").innerHTML = [
      '<span class="ok">覆盖率 ' + clampPct((v.citation_coverage || 0) * 100) + "%</span>",
      "<span>去重 " + items.length + " 条</span>",
      "<span>校验 " + (v.evidence_valid || 0) + "/" + (v.evidence_total || 0) + "</span>",
      v.rejected_count ? "<span>驳回 " + v.rejected_count + "</span>" : "<span>驳回 0</span>",
    ].join("");

    if (!items.length) {
      $("evidenceList").innerHTML =
        '<div class="list-empty">本次没有需要展示的引用证据。无证据的风险已在报告生成前剔除。</div>';
      return;
    }

    let currentFile = "";
    let html = "";
    items.forEach((item) => {
      if (item.file !== currentFile) {
        currentFile = item.file;
        html += '<div class="ev-file-head">' + esc(item.file) + "</div>";
      }
      html +=
        '<div class="evidence-item" data-evidence-key="' +
        esc(item.key) +
        '">' +
        '<span class="ev-line">L' +
        esc(item.line) +
        "</span>" +
        "<div><div class=\"ev-quote\">" +
        esc(item.quote) +
        '</div><div class="ev-tags"><span>' +
        (item.kind === "record" ? "工单记录" : "原文引用") +
        "</span>" +
        (item.policy ? "<span>政策依据</span>" : "") +
        (item.label ? "<span>" + esc(item.label) + "</span>" : "") +
        "</div></div>" +
        '<div class="ev-risk-ids">' +
        esc(item.risks.map((risk) => risk.id).join(" · ")) +
        "</div></div>";
    });
    $("evidenceList").innerHTML = html;
  }

  function addEvidence(map, ev, risk, policy) {
    if (!ev) return;
    const key = [ev.file, ev.line, ev.quote].join("\u0001");
    let item = map.get(key);
    if (!item) {
      item = {
        file: ev.file || "未知文件",
        line: ev.line || 0,
        quote: ev.quote || "",
        kind: ev.kind || "quote",
        label: ev.label || "",
        record_ref: ev.record_ref || {},
        risks: [],
        policy: policy,
      };
      map.set(key, item);
    } else if (ev.kind === "record" && item.kind !== "record") {
      item.kind = "record";
      item.record_ref = ev.record_ref || item.record_ref;
    }
    if (!item.risks.some((entry) => entry.id === risk.id)) {
      item.risks.push({ id: risk.id, title: risk.title, severity: risk.severity });
    }
    if (policy) item.policy = true;
  }

  /* ---------------------------------------------------------------- trace */

  function renderTrace(payload) {
    $("planList").innerHTML = (payload.plan || [])
      .map(
        (step) =>
          '<div class="plan-item"><span class="plan-step">' +
          esc(step.step) +
          '</span><div class="plan-body"><b>' +
          esc(step.skill) +
          "</b><span>" +
          esc(step.reason) +
          "</span></div></div>"
      )
      .join("");

    $("traceList").innerHTML = (payload.trace || [])
      .map((event) => {
        const label = TRACE_TYPE[event.type] || event.type;
        const duration = event.duration_ms ? event.duration_ms + "ms" : "";
        return (
          '<div class="trace-item" data-type="' +
          esc(event.type) +
          '">' +
          '<span class="trace-ts">' +
          esc(event.ts) +
          "</span>" +
          '<div class="trace-msg"><em>' +
          esc(label) +
          "</em><b>" +
          esc(event.skill) +
          "</b>" +
          esc(event.message) +
          (event.attempt > 1 ? " · 第 " + esc(event.attempt) + " 次" : "") +
          "</div>" +
          '<span class="trace-dur">' +
          esc(duration) +
          "</span></div>"
        );
      })
      .join("");
  }

  /* ---------------------------------------------------------------- drawer */

  function openDrawer(eyebrow, title, html) {
    const drawer = $("drawer");
    const overlay = $("overlay");
    clearTimeout(state.drawerTimer);
    $("drawerEyebrow").textContent = eyebrow;
    $("drawerTitle").textContent = title;
    $("drawerBody").innerHTML = html;
    drawer.hidden = false;
    overlay.hidden = false;
    state.drawerOpen = true;
    document.body.classList.add("no-scroll");
    requestAnimationFrame(() => {
      drawer.classList.add("open");
      overlay.classList.add("show");
    });
    $("drawerClose").focus();
  }

  function closeDrawer(immediate) {
    const drawer = $("drawer");
    const overlay = $("overlay");
    if (!state.drawerOpen && drawer.hidden) return;
    state.drawerOpen = false;
    drawer.classList.remove("open");
    overlay.classList.remove("show");
    clearTimeout(state.drawerTimer);
    state.drawerTimer = setTimeout(() => {
      drawer.hidden = true;
      if (!state.modalOpen) overlay.hidden = true;
    }, immediate ? 0 : 270);
    if (!state.modalOpen) document.body.classList.remove("no-scroll");
  }

  function openRiskById(id) {
    if (!state.result) return;
    const risk = (state.result.risks || []).find((entry) => entry.id === id);
    if (!risk) {
      toast("风险 " + id + " 不存在或已被剔除", "warn");
      return;
    }
    openDrawer("RISK · " + risk.id, risk.title, riskDrawerHtml(risk));
  }

  function riskDrawerHtml(risk) {
    const evidence = risk.evidence || [];
    const policy = risk.policy_basis || [];
    return (
      '<div class="detail-meta sev-' +
      esc(risk.severity) +
      '">' +
      '<span class="sev">' +
      esc(severityLabel(risk.severity)) +
      "</span><span>" +
      esc(categoryLabel(risk)) +
      "</span><span>风险分 " +
      esc(risk.score) +
      "/99</span><span>置信度 " +
      esc(clampPct((risk.confidence || 0) * 100)) +
      "%</span><span>规则 " +
      esc(risk.rule_id) +
      "</span>" +
      (risk.needs_human_review ? "<span>需人工复核</span>" : "") +
      "</div>" +
      '<section class="detail-section"><h3>事实</h3><p>' +
      esc(risk.summary) +
      "</p></section>" +
      '<section class="detail-section"><h3>业务影响</h3><p>' +
      esc(risk.impact) +
      "</p></section>" +
      '<section class="detail-section"><h3>建议动作</h3><div class="detail-callout">' +
      esc(risk.recommendation) +
      "</div></section>" +
      '<section class="detail-section"><h3>证据链 · ' +
      evidence.length +
      " 条</h3>" +
      (evidence.length ? evidence.map(evidenceHtml).join("") : '<p class="list-empty">无引用证据</p>') +
      "</section>" +
      (policy.length
        ? '<section class="detail-section"><h3>政策 / 制度依据</h3>' + policy.map(evidenceHtml).join("") + "</section>"
        : "") +
      (risk.needs_human_review
        ? '<div class="human-note">该结论涉及对外动作或高价值客户，执行前必须由责任人复核并留痕。</div>'
        : "")
    );
  }

  function evidenceHtml(ev) {
    const refs = ev.record_ref && typeof ev.record_ref === "object" ? ev.record_ref : {};
    const rows = Object.keys(refs)
      .filter((key) => refs[key] !== "" && refs[key] != null)
      .map(
        (key) =>
          "<div><span>" +
          esc(RECORD_LABEL[key] || key) +
          "</span><b>" +
          esc(refs[key]) +
          "</b></div>"
      )
      .join("");
    return (
      '<div class="ev-block"><div class="ev-block-head"><span>' +
      esc(ev.file) +
      ":" +
      esc(ev.line) +
      '</span><span class="ev-kind">' +
      (ev.kind === "record" ? "工单记录" : "原文引用") +
      "</span>" +
      (ev.label ? "<span>" + esc(ev.label) + "</span>" : "") +
      '</div><div class="ev-quote-full">“' +
      esc(ev.quote) +
      "”</div>" +
      (rows ? '<div class="record-grid">' + rows + "</div>" : "") +
      "</div>"
    );
  }

  function openEvidenceByKey(key) {
    const item = state.evidenceIndex.get(key);
    if (!item) return;
    const risks = item.risks
      .map(
        (risk) =>
          '<div class="risk-ref" data-risk-id="' +
          esc(risk.id) +
          '" role="button" tabindex="0"><b>' +
          esc(risk.id) +
          "</b><span>" +
          esc(risk.title) +
          "</span></div>"
      )
      .join("");
    const html =
      '<div class="detail-meta"><span>' +
      esc(item.kind === "record" ? "工单记录" : "原文引用") +
      "</span><span>" +
      esc(item.file) +
      ":" +
      esc(item.line) +
      "</span>" +
      (item.policy ? "<span>政策依据</span>" : "") +
      (item.label ? "<span>" + esc(item.label) + "</span>" : "") +
      "</div>" +
      '<section class="detail-section"><h3>逐字引用</h3><div class="detail-callout">“' +
      esc(item.quote) +
      "”</div></section>" +
      '<section class="detail-section"><h3>支撑的风险 · ' +
      item.risks.length +
      " 项</h3><div class=\"risk-ref-list\">" +
      risks +
      "</div></section>" +
      '<p class="ev-label">该引用已通过逐字校验；点击风险可继续查看处置建议。</p>';
    openDrawer("EVIDENCE · " + item.file, "证据链详情", html);
  }

  /* ---------------------------------------------------------------- modal */

  function setNav(kind) {
    $("navWorkbench").classList.toggle("active", kind === "workbench");
    $("navEval").classList.toggle("active", kind === "eval");
    $("navTools").classList.toggle("active", kind === "tools");
  }

  function openModal(kind) {
    closeDrawer(true);
    const modal = $("modal");
    clearTimeout(state.modalTimer);
    state.modalOpen = true;
    modal.hidden = false;
    document.body.classList.add("no-scroll");
    setNav(kind);
    requestAnimationFrame(() => modal.classList.add("open"));
    if (kind === "eval") {
      $("modalEyebrow").textContent = "REGRESSION GATE";
      $("modalTitle").textContent = "回归评测";
      loadEval();
    } else {
      $("modalEyebrow").textContent = "SKILL CATALOG";
      $("modalTitle").textContent = "Skill 工具链";
      renderToolsModal();
    }
    $("modalClose").focus();
  }

  function closeModal() {
    const modal = $("modal");
    if (!state.modalOpen) return;
    state.modalOpen = false;
    modal.classList.remove("open");
    clearTimeout(state.modalTimer);
    state.modalTimer = setTimeout(() => {
      modal.hidden = true;
    }, 210);
    if (!state.drawerOpen) document.body.classList.remove("no-scroll");
    setNav("workbench");
  }

  async function loadEval() {
    if (state.evalLoading) return;
    state.evalLoading = true;
    $("modalBody").innerHTML =
      '<div class="eval-loading"><div class="spinner"></div>正在跑 4 个回归用例，通常 1 秒内完成…</div>';
    try {
      const result = await api("/api/eval");
      state.evalResult = result;
      renderEval(result);
    } catch (err) {
      $("modalBody").innerHTML = '<div class="list-empty">评测失败：' + esc(err.message) + "</div>";
    } finally {
      state.evalLoading = false;
    }
  }

  function renderEval(result) {
    const cases = result.cases || [];
    const pct = clampPct(result.average_score);
    const summary =
      '<div class="eval-summary">' +
      '<div class="eval-score" style="--pct:' +
      pct +
      '">' +
      esc(result.average_score) +
      "</div>" +
      '<div class="eval-summary-copy"><h3>' +
      esc(result.passed) +
      " / " +
      esc(result.total_cases) +
      " 用例通过</h3><p>生成于 " +
      esc(result.generated_at) +
      "</p><div class=\"eval-pills\"><span class=\"eval-badge\">平均分 " +
      esc(result.average_score) +
      "</span><span class=\"eval-badge\">引用覆盖率 100% 门槛</span>" +
      (result.passed === result.total_cases
        ? '<span class="eval-badge">回归门槛通过</span>'
        : '<span class="eval-badge fail">存在回归失败</span>') +
      "</div></div>" +
      '<button type="button" class="ghost-btn small" id="evalRefresh" style="margin-left:auto">重新评测</button>' +
      "</div>";

    const cards = cases
      .map(
        (entry) =>
          '<div class="eval-case ' +
          (entry.passed ? "" : "fail") +
          '">' +
          '<div class="eval-case-head"><span class="eval-badge ' +
          (entry.passed ? "" : "fail") +
          '">' +
          (entry.passed ? "通过" : "失败") +
          "</span><h4>" +
          esc(entry.name) +
          '</h4><span class="eval-case-score">' +
          esc(entry.score) +
          "</span></div>" +
          '<div class="eval-stats"><span>风险 ' +
          esc(entry.risk_total) +
          "</span><span>严重 " +
          esc(entry.critical) +
          "</span><span>引用 " +
          esc(clampPct(entry.citation_coverage * 100)) +
          "%</span><span>待办覆盖 " +
          esc(clampPct(entry.todo_coverage * 100)) +
          "%</span><span>步骤 " +
          esc(entry.steps) +
          "</span><span>" +
          esc(entry.duration_ms) +
          " ms</span></div>" +
          (entry.violations && entry.violations.length
            ? '<ul class="eval-violations">' +
              entry.violations.map((v) => "<li>" + esc(v) + "</li>").join("") +
              "</ul>"
            : "") +
          "</div>"
      )
      .join("");

    $("modalBody").innerHTML =
      summary +
      cards +
      '<p class="ev-label" style="margin-top:12px">评测集用于防止规则改动后“变安静”或“变吵”，不是行业基准。' +
      "用例覆盖全量资料、仅工单、无工单、干净样本四种组合。</p>";
  }

  function renderToolsModal() {
    if (!state.tools) {
      $("modalBody").innerHTML =
        '<div class="eval-loading"><div class="spinner"></div>正在读取工具目录…</div>';
      loadTools().then(() => {
        if (state.tools) renderToolsModal();
        else $("modalBody").innerHTML = '<div class="list-empty">工具目录加载失败，请确认本地服务已启动。</div>';
      });
      return;
    }
    const cards = state.tools
      .map((tool) => {
        const input = tool.input || {};
        const output = tool.output || {};
        const required = (input.required || []).join(", ") || "—";
        const outputs = Object.keys(output.properties || {}).join(", ") || "—";
        return (
          '<article class="tool-card"><div class="tool-card-head"><h3>' +
          esc(tool.title || tool.name) +
          "</h3><code>" +
          esc(tool.name) +
          "</code><span>" +
          esc(tool.timeout_seconds || "—") +
          "s</span></div><p>" +
          esc(tool.description || "") +
          '</p><div class="tool-io">in: ' +
          esc(required) +
          "<br />out: " +
          esc(outputs) +
          "</div>" +
          '<details><summary>JSON Schema</summary><pre class="tool-schema">' +
          esc(JSON.stringify({ input: input, output: output }, null, 2)) +
          "</pre></details></article>"
        );
      })
      .join("");
    $("modalBody").innerHTML =
      '<div class="tool-grid">' +
      cards +
      "</div>" +
      '<p class="ev-label" style="margin-top:12px">Planner 只认识 Skill 名称与 Schema，不依赖内部实现；每个 Skill 都可以单独测试与替换。</p>';
  }

  /* ---------------------------------------------------------------- tabs */

  function setActiveTab(name) {
    $$(".tab").forEach((tab) => tab.classList.toggle("active", tab.dataset.tab === name));
    $$(".tab-panel").forEach((panel) => panel.classList.toggle("active", panel.id === "panel-" + name));
  }

  /* ---------------------------------------------------------------- downloads */

  async function downloadArtifact(kind) {
    if (!state.result) {
      toast("还没有可下载的结果", "warn");
      return;
    }
    const runId = state.result.run_id;
    try {
      const res = await fetch(
        "/api/runs/" + encodeURIComponent(runId) + "/" + (kind === "todos" ? "todos.csv" : "report.md")
      );
      if (!res.ok) {
        let message = "下载失败（HTTP " + res.status + "）";
        try {
          const detail = await res.json();
          message = detail.detail || detail.error || message;
        } catch (err) {
          /* keep default */
        }
        throw new Error(message);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "CXSentinel-" + runId + (kind === "todos" ? "-todos.csv" : "-report.md");
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      setTimeout(() => URL.revokeObjectURL(url), 1500);
      toast(kind === "todos" ? "待办 CSV 已开始下载" : "报告 Markdown 已开始下载", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  /* ---------------------------------------------------------------- events */

  function bindEvents() {
    const dropzone = $("dropzone");
    dropzone.addEventListener("click", () => $("fileInput").click());
    dropzone.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        $("fileInput").click();
      }
    });
    ["dragenter", "dragover"].forEach((name) => {
      dropzone.addEventListener(name, (event) => {
        event.preventDefault();
        dropzone.classList.add("dragging");
      });
    });
    ["dragleave", "drop"].forEach((name) => {
      dropzone.addEventListener(name, (event) => {
        event.preventDefault();
        dropzone.classList.remove("dragging");
      });
    });
    dropzone.addEventListener("drop", (event) => {
      if (event.dataTransfer && event.dataTransfer.files) uploadFiles(event.dataTransfer.files);
    });
    $("fileInput").addEventListener("change", (event) => uploadFiles(event.target.files));

    $("sampleList").addEventListener("change", (event) => {
      const input = event.target.closest('input[type="checkbox"]');
      if (!input) return;
      if (input.checked) state.selected.add(input.value);
      else state.selected.delete(input.value);
      const item = input.closest(".sample-item");
      if (item) item.classList.toggle("selected", input.checked);
      updateRunButton();
    });

    $("uploadList").addEventListener("click", (event) => {
      const button = event.target.closest("[data-upload-path]");
      if (!button) return;
      const path = button.dataset.uploadPath;
      state.uploads = state.uploads.filter((file) => file.path !== path);
      renderUploads();
      updateRunButton();
    });

    $("selectDemo").addEventListener("click", () => {
      selectSamples(() => true);
      toast("已选择全部示例资料", "ok");
    });
    $("clearSelection").addEventListener("click", clearSampleSelection);
    $("heroRun").addEventListener("click", () => {
      selectSamples((sample) => sample.group === "demo");
      runAnalysis();
    });
    $("heroEval").addEventListener("click", () => openModal("eval"));
    $("runBtn").addEventListener("click", runAnalysis);
    $("rerunBtn").addEventListener("click", runAnalysis);

    $("severityFilters").addEventListener("click", (event) => {
      const chip = event.target.closest("[data-sev]");
      if (!chip) return;
      state.filter.severity = chip.dataset.sev;
      $$("#severityFilters .chip").forEach((item) => item.classList.toggle("active", item === chip));
      renderRisks();
    });
    $("categoryFilter").addEventListener("change", (event) => {
      state.filter.category = event.target.value;
      renderRisks();
    });
    let searchTimer = null;
    $("riskSearch").addEventListener("input", (event) => {
      const value = event.target.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.filter.query = value;
        renderRisks();
      }, 120);
    });

    $("riskList").addEventListener("click", (event) => {
      const card = event.target.closest("[data-risk-id]");
      if (card) openRiskById(card.dataset.riskId);
    });
    $("riskList").addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      const card = event.target.closest("[data-risk-id]");
      if (card) {
        event.preventDefault();
        openRiskById(card.dataset.riskId);
      }
    });

    $("todoList").addEventListener("click", (event) => {
      const ref = event.target.closest(".todo-risk");
      if (ref) openRiskById(ref.dataset.riskId);
    });

    $("evidenceList").addEventListener("click", (event) => {
      const item = event.target.closest("[data-evidence-key]");
      if (item) openEvidenceByKey(item.dataset.evidenceKey);
    });

    $("drawerBody").addEventListener("click", (event) => {
      const ref = event.target.closest(".risk-ref[data-risk-id]");
      if (ref) openRiskById(ref.dataset.riskId);
    });
    $("drawerBody").addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      const ref = event.target.closest(".risk-ref[data-risk-id]");
      if (ref) {
        event.preventDefault();
        openRiskById(ref.dataset.riskId);
      }
    });
    $("drawerClose").addEventListener("click", () => closeDrawer());
    $("overlay").addEventListener("click", () => closeDrawer());

    $$(".tab").forEach((tab) => {
      tab.addEventListener("click", () => setActiveTab(tab.dataset.tab));
    });

    $("navWorkbench").addEventListener("click", () => {
      closeModal();
      setNav("workbench");
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
    $("navEval").addEventListener("click", () => openModal("eval"));
    $("navTools").addEventListener("click", () => openModal("tools"));

    $("modalClose").addEventListener("click", closeModal);
    $("modal").addEventListener("click", (event) => {
      if (event.target === $("modal")) closeModal();
    });
    $("modalBody").addEventListener("click", (event) => {
      if (event.target.closest("#evalRefresh")) loadEval();
    });

    $("downloadReport").addEventListener("click", () => downloadArtifact("report"));
    $("downloadTodos").addEventListener("click", () => downloadArtifact("todos"));
    $("copyReport").addEventListener("click", () => {
      copyText(state.result && state.result.report_markdown, "Markdown 报告");
    });
    $("copyJson").addEventListener("click", () => {
      copyText(state.result ? JSON.stringify(state.result, null, 2) : "", "JSON");
    });

    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      if (state.modalOpen) closeModal();
      else if (state.drawerOpen) closeDrawer();
    });

    window.addEventListener("dragover", (event) => {
      if (event.dataTransfer) event.preventDefault();
    });
    window.addEventListener("drop", (event) => {
      if (event.dataTransfer) event.preventDefault();
    });
  }

  /* ---------------------------------------------------------------- boot */

  function boot() {
    bindEvents();
    loadHealth();
    loadTools();
    loadSamples();
    updateRunButton();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
