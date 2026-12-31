async function api(path, options) {
  const response = await fetch(path, options);
  return response.json();
}

function escapeHtml(value) {
  return String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
}

function setStatus(element, message, error = false) {
  element.textContent = message;
  element.classList.toggle("error", error);
}

async function saveSetting(button, status, path, method, payload, onSaved) {
  button.disabled = true;
  setStatus(status, "正在处理…");
  try {
    const result = await api(path, {
      method,
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    if (!result.success) throw new Error(result.error?.message || "请检查输入后重试");
    setStatus(status, onSaved(result.data));
    return true;
  } catch (error) {
    setStatus(status, error.message, true);
    return false;
  } finally {
    button.disabled = false;
  }
}

async function loadSettings() {
  const status = document.querySelector("#settings-status");
  const result = await api("/api/settings").catch(() => null);
  if (!result?.success) return setStatus(status, result?.error?.message || "无法加载设置", true);
  setStatus(status, "");
  const data = result.data;
  const profileByStudent = {};
  (data.grade_profiles || []).forEach(profile => {
    if (profile.is_current) profileByStudent[profile.student_id] = profile;
  });
  const textbookByStudentSubject = {};
  (data.textbooks || []).forEach(item => {
    if (item.is_current) textbookByStudentSubject[item.student_id + "|" + item.subject] = item.edition_name;
  });
  document.querySelectorAll(".student-settings").forEach(fieldset => {
    const studentId = fieldset.dataset.student;
    const profile = profileByStudent[studentId];
    if (profile) {
      fieldset.querySelector("[name=academic_year]").value = profile.academic_year || "2026-2027";
      fieldset.querySelector("[name=semester]").value = profile.semester || "上学期";
      fieldset.querySelector("[name=grade]").value = profile.grade || "三年级";
    }
    fieldset.querySelector("[name=chinese_textbook]").value =
      textbookByStudentSubject[studentId + "|语文"] || "人教版";
    fieldset.querySelector("[name=math_textbook]").value =
      textbookByStudentSubject[studentId + "|数学"] || "人教版";
    fieldset.querySelector("[name=english_textbook]").value =
      textbookByStudentSubject[studentId + "|英语"] || "人教版";
  });
  const models = Object.values(data.models);
  const routing = {
    "vision-primary": ["vision_primary", "vision"],
    "vision-fallback": ["vision_fallback", "vision"],
    "material-model": ["material", "chat"],
    "practice-model": ["practice", "chat"],
    "review-model": ["review", "chat"],
    "audit-model": ["audit", "chat"],
    "quality-audit-model": ["quality_audit", "chat"],
    "last-resort-model": ["last_resort", "chat"],
  };
  Object.entries(routing).forEach(([id, [role, capability]]) => {
    const select = document.getElementById(id);
    const active = data.routing[role] || "";
    select.replaceChildren(
      new Option("未设置", ""),
      ...models.filter(model => {
        if (role === "last_resort") return model.paid_fallback;
        if (model.paid_fallback) return false;
        return model.name === active || model.capabilities.includes(capability);
      }).map(model => new Option(model.display_name && model.paid_fallback ? `${model.name}（${model.display_name}）` : model.name, model.name)),
    );
    select.value = active;
  });

  const list = document.querySelector("#model-settings-list");
  const expanded = new Set(Array.from(list.querySelectorAll("details[open]"), card => card.dataset.model));
  list.innerHTML = models.map(model => `
    <details class="model-card" data-model="${escapeHtml(model.name)}" ${expanded.has(model.name) ? "open" : ""}>
      <summary><strong>${escapeHtml(model.name)}</strong><small>${escapeHtml(model.provider)}</small>
        <span class="pill ${model.enabled ? "pill--completed" : ""}">${model.enabled ? "已启用" : "已停用"}</span></summary>
      <div class="model-card-body">
        <form class="model-form">
          <div class="model-fields">
            <label>模型 ID<input name="model_id" value="${escapeHtml(model.model_id)}" required></label>
            <label>温度<input name="temperature" type="number" min="0" max="2" step="0.1" value="${escapeHtml(model.temperature)}" required></label>
            <label>最大 Token<input name="max_tokens" type="number" min="1" placeholder="留空=不限制" value="${model.max_tokens == null ? "" : escapeHtml(model.max_tokens)}"></label>
            <label>超时（秒）<input name="timeout_seconds" type="number" min="1" value="${escapeHtml(model.timeout_seconds)}" required></label>
            <label>服务商<select name="provider">
              ${Object.keys(data.providers).map(name => `<option value="${escapeHtml(name)}" ${name === model.provider ? "selected" : ""}>${escapeHtml(name)}</option>`).join("")}
            </select></label>
            <label>启用状态<select name="enabled"><option value="true" ${model.enabled ? "selected" : ""}>启用</option><option value="false" ${model.enabled ? "" : "selected"}>停用</option></select></label>
          </div>
          <div class="form-actions"><button type="submit" class="button button--primary">保存模型参数</button><span class="save-status" role="status"></span></div>
        </form>
        <form class="model-credentials">
          <div class="form-inline"><label>${escapeHtml(model.provider)} API Key
            <input name="api_key" type="password" autocomplete="off"
              placeholder="${data.providers[model.provider]?.key_configured ? "已配置，可在当前服务中替换" : "输入 API Key"}" required>
          </label><button type="submit" class="button">应用 API Key</button></div>
          <span class="save-status" role="status"></span>
        </form>
      </div>
    </details>
  `).join("") || '<p class="muted">暂无模型配置</p>';

  list.querySelectorAll(".model-card").forEach(card => {
    const model = data.models[card.dataset.model];
    const path = "/api/settings/model/" + encodeURIComponent(model.name);
    const fields = card.querySelector(".model-form");
    fields.addEventListener("submit", async event => {
      event.preventDefault();
      const values = new FormData(fields);
      const provider = values.get("provider");
      const ok = await saveSetting(fields.querySelector("button"), fields.querySelector(".save-status"), path, "PUT", {
        provider, model_id: values.get("model_id"), capabilities: model.capabilities,
        enabled: values.get("enabled") === "true", temperature: Number(values.get("temperature")),
        max_tokens: values.get("max_tokens") === "" ? null : Number(values.get("max_tokens")),
        timeout_seconds: Number(values.get("timeout_seconds")),
      }, () => {
        const enabled = values.get("enabled") === "true";
        card.querySelector("summary .pill").textContent = enabled ? "已启用" : "已停用";
        card.querySelector("summary .pill").classList.toggle("pill--completed", enabled);
        return "模型参数已保存。";
      });
      if (ok && provider !== model.provider) {
        await loadSettings();
        setStatus(document.querySelector("#settings-status"), "已更新模型与服务商。");
      }
    });
    const credentials = card.querySelector(".model-credentials");
    credentials.addEventListener("submit", async event => {
      event.preventDefault();
      const input = credentials.elements.api_key;
      const ok = await saveSetting(credentials.querySelector("button"), credentials.querySelector(".save-status"),
        path + "/api-key", "PUT", {api_key: input.value}, () => "已应用于当前服务进程。");
      if (ok) {
        input.value = "";
        input.placeholder = "已配置，可在当前服务中替换";
      }
    });
  });
}

const deletingTasks = new Set();
const TASK_PAGE_SIZE = 10;
const MAX_TASK_PAGES = 100;
let taskHistoryPage = 1;
let lastRenderedTaskPage = 0;
let taskLoadVersion = 0;
const studentNames = {S001: "哥哥", S002: "妹妹"};
const taskStatusNames = {
  pending: "排队中", processing: "处理中", inputs_validated: "校验输入",
  vision_completed: "识别完成", verification_completed: "复核完成", analysis_saved: "批改已保存",
  material_generated: "教材已编写", docx_created: "排版处理中",
  docx_generated: "Word 文档已生成",
  pdf_pending: "正在生成 PDF", pdf_exporting: "正在生成 PDF", pdf_generated: "PDF 已生成",
  completed: "已完成", failed: "处理失败", cancelled: "已停止",
};
const archiveStatusNames = {
  archive_pending: "待归档", archive_completed: "已归档", archive_failed: "归档失败", archive_skipped: "未归档",
};

function stageLabel(task) {
  if (task.error_step === "docx") return "Word 文档生成失败";
  if (task.error_step === "pdf") return "PDF 生成失败";
  const name = task.processing_status || task.status;
  return taskStatusNames[name] || name;
}

function pdfFailureMessage(task) {
  if (!["docx", "pdf"].includes(task.error_step) || !task.processing_error) return "";
  try {
    return JSON.parse(task.processing_error).message || "";
  } catch (_) {
    return "";
  }
}

function renderTaskPagination(pagination) {
  const container = document.querySelector("#task-history-pagination");
  const info = document.querySelector("#task-history-info");
  const controls = document.querySelector("#task-history-pages");
  const input = document.querySelector("#task-history-page-input");
  const total = Number(pagination?.total || 0);
  const totalPages = Math.max(1, Math.min(Number(pagination?.total_pages || 1), MAX_TASK_PAGES));
  if (!pagination || !total) {
    container.hidden = true;
    info.textContent = "";
    controls.innerHTML = "";
    lastRenderedTaskPage = 0;
    return;
  }
  const pageSize = Number(pagination.page_size || TASK_PAGE_SIZE);
  const page = Math.min(Math.max(Number(pagination.page || 1), 1), totalPages);
  if (lastRenderedTaskPage !== page) {
    input.value = "";
    lastRenderedTaskPage = page;
  }
  input.max = String(Math.min(totalPages, MAX_TASK_PAGES));
  const values = new Set([1, totalPages, page, page - 1, page - 2, page + 1, page + 2]);
  const ordered = Array.from(values).filter(value => value >= 1 && value <= totalPages)
    .sort((left, right) => left - right);
  const items = [];
  let previous = 0;
  ordered.forEach(value => {
    if (previous && value - previous > 1) items.push('<span class="pagination-ellipsis">…</span>');
    items.push(`<button type="button" class="button button--compact pagination-page${value === page ? " is-current" : ""}"
      data-page="${value}" ${value === page ? 'aria-current="page"' : ""}>${value}</button>`);
    previous = value;
  });
  const capped = total > totalPages * pageSize && totalPages === MAX_TASK_PAGES;
  info.textContent = `共 ${total} 条记录，第 ${page} / ${totalPages} 页${capped ? "（最多支持 100 页）" : ""}`;
  controls.innerHTML = `<button type="button" class="button button--compact" data-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>上一页</button>
    ${items.join("")}
    <button type="button" class="button button--compact" data-page="${page + 1}" ${page >= totalPages ? "disabled" : ""}>下一页</button>`;
  container.hidden = false;
}

async function loadTasks() {
  const version = ++taskLoadVersion;
  const requestedPage = Math.min(Math.max(taskHistoryPage, 1), MAX_TASK_PAGES);
  const [historyResult, result] = await Promise.all([
    api(`/api/tasks?page=${requestedPage}&page_size=${TASK_PAGE_SIZE}`),
    api("/api/tasks"),
  ]);
  if (version !== taskLoadVersion) return;
  const pagination = historyResult?.success ? historyResult.pagination : null;
  if (pagination && requestedPage > 1 &&
      (pagination.total_pages === 0 || requestedPage > pagination.total_pages)) {
    taskHistoryPage = Math.max(1, pagination.total_pages || 1);
    return loadTasks();
  }
  taskHistoryPage = requestedPage;
  if (!result.success) return;
  const imageCell = task => {
    const total = Number(task.image_total || 0);
    const current = Number(task.image_current || 0);
    if (total <= 0) {
      return `<span class="image-progress pending">0/0</span>`;
    }
    const complete = current >= total;
    const tone = complete ? "complete" : "processing";
    return `<span class="image-progress ${tone}">${current}/${total}</span>`;
  };
  const formatTimestamp = value => {
    const date = new Date(String(value || "").replace(" ", "T"));
    if (Number.isNaN(date.getTime())) return String(value || "");
    const pad = number => String(number).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
      `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  };
  const taskCells = task => {
    const student = escapeHtml(studentNames[task.student_id] || task.student_id);
    const subject = escapeHtml(task.subject);
    const tone = ["pending", "processing", "completed", "failed"].includes(task.status) ? task.status : "";
    const status = `<span class="pill pill--${tone}">${escapeHtml(stageLabel(task))}</span>`;
    const archiveTitle = task.archive_error ? ` title="${escapeHtml(task.archive_error)}"` : "";
    const archive = `<span${archiveTitle}>${escapeHtml(archiveStatusNames[task.archive_status] || task.archive_status)}</span>`;
    return {student, subject, status, archive};
  };
  document.querySelector("#task-overview").innerHTML = result.data.slice(0, 8).map(task => {
    const {student, subject, status, archive} = taskCells(task);
    return `<tr><td>${student}</td><td>${subject}</td><td>${escapeHtml(task.source_date)}</td><td>${status}</td><td>${imageCell(task)}</td><td>${archive}</td></tr>`;
  }).join("") || '<tr><td colspan="6" class="empty-row">暂无任务，提交作业后会显示在这里。</td></tr>';
  const historyTasks = historyResult?.success ? (historyResult.data || []) : [];
  document.querySelector("#task-history").innerHTML =
    historyTasks.map(task => {
      const {student, subject, status, archive} = taskCells(task);
      const active = task.status === "pending" || task.status === "processing";
      const deleting = deletingTasks.has(task.task_id);
      const action = deleting ? "处理中…" : active ? "停止并删除" : "删除";
      const canArchive = task.status === "completed" &&
        (task.archive_status === "archive_pending" || task.archive_status === "archive_failed");
      const archiveButton = canArchive
        ? `<button type="button" class="button button--compact task-archive" data-task-id="${escapeHtml(task.task_id)}">归档</button>`
        : "";
      const retryButton = task.status === "failed"
        ? `<button type="button" class="button button--compact task-retry" data-task-id="${escapeHtml(task.task_id)}">重试</button>`
        : "";
      const created = escapeHtml(formatTimestamp(task.created_at));
      return `<tr><td class="task-created-at">${created}</td><td class="task-id">${escapeHtml(task.task_id)}</td><td>${student}</td><td>${subject}</td><td>${status}</td><td>${imageCell(task)}</td><td>${archive}</td>
        <td><div class="task-actions">${retryButton}${archiveButton}<button type="button" class="button button--compact task-delete" data-task-id="${escapeHtml(task.task_id)}"
          data-active="${active}" ${deleting ? "disabled" : ""}>${action}</button></div></td></tr>`;
    }).join("") || '<tr><td colspan="8" class="empty-row">暂无任务记录</td></tr>';
  renderTaskPagination(pagination);
  document.querySelector("#material-list").innerHTML = result.data.map(task => {
    const {student, subject, status} = taskCells(task);
    const delivery = task.docx_name
      ? `<a class="button button--primary button--compact" title="${escapeHtml(task.docx_name)}"
        href="/api/tasks/${encodeURIComponent(task.task_id)}/docx">下载 Word</a>`
      : task.pdf_name
        ? `<a class="button button--primary button--compact" title="${escapeHtml(task.pdf_name)}"
          href="/api/tasks/${encodeURIComponent(task.task_id)}/pdf">下载 PDF</a>`
        : '<span class="muted">暂无文档</span>';
    return `<tr><td>${student}</td><td>${subject}</td><td>${escapeHtml(task.source_date)}</td>
      <td title="${escapeHtml(pdfFailureMessage(task))}">${status}</td><td>${delivery}</td></tr>`;
  }).join("") || '<tr><td colspan="5" class="empty-row">暂无学习资料</td></tr>';
  if (document.querySelector("#archive").classList.contains("active")) {
    loadReviews().catch(() => {});
  }
  document.querySelector("#gege-status").textContent =
    result.data.filter(task => task.student_id === "S001").length + " 条任务";
  document.querySelector("#meimei-status").textContent =
    result.data.filter(task => task.student_id === "S002").length + " 条任务";
}

const reviewStatusNames = {
  pending: "排队中", snapshot_created: "快照已创建", processing: "正在生成",
  completed: "已完成", failed: "生成失败",
};

async function loadReviews() {
  const result = await api("/api/reviews");
  if (!result.success) return;
  const rows = result.data || [];
  document.querySelector("#review-list").innerHTML = rows.map(item => {
    const student = escapeHtml(item.student_name || studentNames[item.student_id] || item.student_id);
    const subject = escapeHtml(item.subject);
    const typeLabel = escapeHtml(item.type_label || item.review_type);
    const range = `${escapeHtml(String(item.period_start || "").slice(0, 10))} ~ ${escapeHtml(String(item.period_end || "").slice(0, 10))}`;
    const sources = `${Number(item.source_task_count || 0)} 份 / ${Number(item.source_question_count || 0)} 题`;
    const tone = item.status === "completed" ? "completed" : item.status === "failed" ? "failed" : "processing";
    const statusTitle = item.error_message ? ` title="${escapeHtml(item.error_message)}"` : "";
    const status = `<span class="pill pill--${tone}"${statusTitle}>${escapeHtml(reviewStatusNames[item.status] || item.status)}</span>`;
    let delivery = '<span class="muted">暂无</span>';
    if (item.can_download_docx) {
      delivery = `<a class="button button--primary button--compact" title="${escapeHtml(item.docx_name)}"
        href="/api/reviews/${encodeURIComponent(item.review_task_id)}/docx">下载 Word</a>`;
    } else if (item.can_download_pdf) {
      delivery = `<a class="button button--primary button--compact" title="${escapeHtml(item.pdf_name)}"
        href="/api/reviews/${encodeURIComponent(item.review_task_id)}/pdf">下载 PDF</a>`;
    }
    const regenerate = `<button type="button" class="button button--compact review-regenerate"
      data-student-id="${escapeHtml(item.student_id)}" data-subject="${escapeHtml(item.subject)}"
      data-review-type="${escapeHtml(item.review_type)}">重新生成</button>`;
    return `<tr><td>${student}</td><td>${subject}</td><td>${typeLabel}（第${Number(item.batch_no || 1)}批）</td>
      <td>${range}</td><td>${sources}</td><td>${status}</td><td>${delivery}</td><td>${regenerate}</td></tr>`;
  }).join("") || '<tr><td colspan="8" class="empty-row">暂无复习资料</td></tr>';
}

document.querySelector("#review-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  const body = Object.fromEntries(form.entries());
  const status = document.querySelector("#review-submit-status");
  const button = event.currentTarget.querySelector('button[type="submit"]');
  button.disabled = true;
  setStatus(status, "正在生成复习资料，请稍候…");
  try {
    const result = await api("/api/reviews", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body),
    });
    if (!result.success) throw new Error(result.error?.message || "复习资料生成失败");
    const data = result.data;
    setStatus(status, data.reused
      ? `已复用相同范围的复习资料：${data.title}（第 ${data.batch_no} 批）。`
      : `复习资料已生成：${data.title}（第 ${data.batch_no} 批），可在下方下载 Word 文档。`);
    await loadReviews();
  } catch (error) {
    setStatus(status, error.message, true);
  } finally {
    button.disabled = false;
  }
});

document.querySelector("#review-list").addEventListener("click", async event => {
  const button = event.target.closest(".review-regenerate");
  if (!button) return;
  if (!window.confirm("确定重新生成复习资料？\n系统会创建新批次，不会覆盖已有快照和旧资料。")) return;
  const status = document.querySelector("#review-submit-status");
  button.disabled = true;
  setStatus(status, "正在重新生成复习资料，请稍候…");
  try {
    const result = await api("/api/reviews", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        student_id: button.dataset.studentId,
        subject: button.dataset.subject,
        review_type: button.dataset.reviewType,
        force_new: true,
      }),
    });
    if (!result.success) throw new Error(result.error?.message || "复习资料生成失败");
    setStatus(status, `已生成新批次：${result.data.title}（第 ${result.data.batch_no} 批）。`);
    await loadReviews();
  } catch (error) {
    setStatus(status, error.message, true);
  } finally {
    button.disabled = false;
  }
});

document.querySelector("#task-history-pagination").addEventListener("click", event => {
  const button = event.target.closest("[data-page]");
  if (!button || button.disabled) return;
  const page = Number(button.dataset.page);
  if (!Number.isInteger(page) || page < 1 || page > MAX_TASK_PAGES || page === taskHistoryPage) return;
  const status = document.querySelector("#task-history-status");
  status.className = "save-status";
  status.textContent = "";
  taskHistoryPage = page;
  loadTasks().catch(() => {});
});

document.querySelector("#task-history-jump").addEventListener("submit", event => {
  event.preventDefault();
  const input = document.querySelector("#task-history-page-input");
  const status = document.querySelector("#task-history-status");
  const maxPage = Math.min(Number(input.max) || MAX_TASK_PAGES, MAX_TASK_PAGES);
  const raw = input.value.trim();
  const page = Number(raw);
  if (!raw || !Number.isInteger(page) || page < 1 || page > maxPage) {
    status.className = "save-status error";
    status.textContent = `请输入 1 到 ${maxPage} 之间的页码。`;
    input.focus();
    return;
  }
  status.className = "save-status";
  status.textContent = "";
  if (page === taskHistoryPage) {
    input.value = "";
    return;
  }
  taskHistoryPage = page;
  input.value = "";
  loadTasks().catch(() => {});
});

document.querySelector("#task-history").addEventListener("click", async event => {
  const retryButton = event.target.closest(".task-retry");
  if (retryButton) {
    const taskId = retryButton.dataset.taskId;
    const status = document.querySelector("#task-history-status");
    status.className = "save-status";
    status.textContent = "正在重新提交任务…";
    retryButton.disabled = true;
    try {
      const result = await api("/api/tasks/" + encodeURIComponent(taskId) + "/retry", {method: "POST"});
      if (!result.success) throw new Error(result.error?.message || "重试失败");
      status.textContent = result.data.started
        ? "任务已重新进入队列，请稍候。"
        : (result.data.reason || "任务已提交。");
    } catch (error) {
      status.classList.add("error");
      status.textContent = "重试失败：" + error.message;
    } finally {
      await loadTasks().catch(() => {});
    }
    return;
  }
  const archiveButton = event.target.closest(".task-archive");
  if (archiveButton) {
    const taskId = archiveButton.dataset.taskId;
    const status = document.querySelector("#task-history-status");
    status.className = "save-status";
    status.textContent = "正在归档…";
    archiveButton.disabled = true;
    try {
      const result = await api("/api/tasks/" + encodeURIComponent(taskId) + "/archive", {method: "POST"});
      if (!result.success) throw new Error(result.error?.message || "归档失败");
      status.textContent = result.data.already ? "任务已归档。" : "任务已归档到已完成目录。";
    } catch (error) {
      status.classList.add("error");
      status.textContent = "归档失败：" + error.message;
    } finally {
      await loadTasks().catch(() => {});
    }
    return;
  }
  const button = event.target.closest(".task-delete");
  if (!button) return;
  const {taskId, active} = button.dataset;
  if (deletingTasks.has(taskId)) return;
  const action = active === "true" ? "停止并删除" : "删除";
  if (!window.confirm(`确定${action}任务 ${taskId}？\n作业照片、已生成的教材和已保存的学习记录会保留。`)) return;

  const status = document.querySelector("#task-history-status");
  status.className = "save-status";
  status.textContent = "正在处理…";
  deletingTasks.add(taskId);
  button.disabled = true;
  button.textContent = "处理中…";
  let deleted = false;
  try {
    const result = await api("/api/tasks/" + encodeURIComponent(taskId), {method: "DELETE"});
    if (!result.success && result.error?.code !== "TASK_NOT_FOUND") {
      throw new Error(result.error?.message || "请稍后重试");
    }
    ++taskLoadVersion;
    deleted = true;
    status.textContent = "任务已从历史删除。";
  } catch (error) {
    status.classList.add("error");
    status.textContent = "删除失败：" + error.message;
  } finally {
    deletingTasks.delete(taskId);
    const current = Array.from(document.querySelectorAll("#task-history .task-delete"))
      .find(item => item.dataset.taskId === taskId);
    if (deleted) {
      current?.closest("tr")?.remove();
    } else if (current) {
      current.disabled = false;
      current.textContent = current.dataset.active === "true" ? "停止并删除" : "删除";
    }
    await loadTasks().catch(() => {});
  }
});

let browserRoot = "/Users/alston/Documents/Alston_Docker/小学辅导";
let browserCurrent = browserRoot;
let browserParent = null;

async function loadFolderBrowser(path) {
  const target = path || browserCurrent || browserRoot;
  const folderStatus = document.querySelector("#folder-status");
  const result = await api("/api/workspace/list?path=" + encodeURIComponent(target));
  if (!result.success) {
    const missing = result.error?.code === "DIRECTORY_NOT_FOUND";
    const parentPath = target.includes("/") ? target.slice(0, target.lastIndexOf("/")) : "";
    if (missing && parentPath && parentPath !== target &&
        (parentPath === browserRoot || parentPath.startsWith(browserRoot + "/"))) {
      const loaded = await loadFolderBrowser(parentPath);
      if (loaded) setStatus(folderStatus, "原目录已不存在或已归档，已返回上级目录。");
      return loaded;
    }
    setStatus(folderStatus, result.error?.message || "无法加载目录，请稍后重试。", true);
    return false;
  }
  browserRoot = result.data.root;
  browserCurrent = result.data.current;
  browserParent = result.data.parent;
  document.querySelector("#folder-current").textContent = browserCurrent;
  document.querySelector("#folder-parent").disabled = false;
  document.querySelector("#folder-parent").title = browserParent ? "返回上级目录" : "已在资料目录根目录";
  setStatus(folderStatus, "");
  document.querySelector("#folder-directories").innerHTML =
    result.data.directories.map(folder =>
      `<button type="button" class="folder-directory" data-path="${escapeHtml(folder.path)}">📁 ${escapeHtml(folder.name)}</button>`
    ).join("") +
    (result.data.files.length
      ? `<div class="folder-note">图片：${result.data.files.length} 张</div>`
      : '<div class="folder-note">此目录暂无支持的作业图片</div>');
  document.querySelectorAll(".folder-directory").forEach(button => {
    button.addEventListener("click", () => loadFolderBrowser(button.dataset.path));
  });
  return true;
}

document.querySelector("#browse-folder").addEventListener("click", async () => {
  const browser = document.querySelector("#folder-browser");
  browser.hidden = !browser.hidden;
  if (browser.hidden) return;
  const form = document.querySelector("#task-form");
  const payload = {
    grade: form.querySelector("[name=grade]").value.trim(),
    subject: form.querySelector("[name=subject]").value.trim(),
  };
  const folderStatus = document.querySelector("#folder-status");
  let target = document.querySelector("#source-folder").value;
  let matched = true;
  try {
    const result = await api("/api/workspace/prepare", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    if (!result.success) throw new Error(result.error?.message || "无法定位作业目录");
    target = result.data.path;
    matched = result.data.matched !== false;
  } catch (error) {
    setStatus(folderStatus, error.message, true);
    return;
  }
  await loadFolderBrowser(target);
  if (!matched) setStatus(folderStatus, "对应目录不存在，已定位到上级目录。");
});

document.querySelector("#folder-parent").addEventListener("click", async () => {
  const folderStatus = document.querySelector("#folder-status");
  if (!browserParent) {
    setStatus(folderStatus, "已位于资料目录根目录，无法继续返回上级。");
    return;
  }
  await loadFolderBrowser(browserParent);
});

document.querySelector("#folder-select").addEventListener("click", () => {
  document.querySelector("#source-folder").value = browserCurrent;
  document.querySelector("#folder-browser").hidden = true;
});

const navItems = Array.from(document.querySelectorAll(".nav"));
function showPageFromUrl() {
  const requested = location.hash.slice(1);
  const page = navItems.some(item => item.dataset.view === requested) ? requested : "overview";
  navItems.forEach(item => {
    const selected = item.dataset.view === page;
    item.classList.toggle("active", selected);
    if (selected) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  });
  document.querySelectorAll(".view").forEach(view => view.classList.toggle("active", view.id === page));
  if (page === "settings") loadSettings();
  if (page === "logs") loadLogs();
  if (page === "archive") loadReviews().catch(() => {});
}
window.addEventListener("hashchange", showPageFromUrl);

const taskStudentSelect = document.querySelector("#task-form [name=student_id]");
const taskGradeSelect = document.querySelector("#task-form [name=grade]");
function syncTaskGrade() {
  taskGradeSelect.value = taskStudentSelect.value === "S001" ? "四年级" : "三年级";
}
taskStudentSelect.addEventListener("change", syncTaskGrade);
syncTaskGrade();

document.querySelector("#task-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  const body = Object.fromEntries(form.entries());
  const sourceFolder = String(body.source_folder || "").replace(/\/+$/, "");
  body.source_date = sourceFolder.slice(sourceFolder.lastIndexOf("/") + 1);
  body.grade_profile_id = body.grade === "三年级" ? "G3" : "G4";
  await saveSetting(event.currentTarget.querySelector('button[type="submit"]'),
    document.querySelector("#submit-result"), "/api/tasks", "POST", body, data =>
      data.created ? `任务已创建：${data.task_id}。完成后可在「学习资料」下载 Word 文档。` : `已找到相同任务：${data.task_id}。`);
  await refreshTasks();
});

document.querySelector("#grade-form").addEventListener("submit", async event => {
  event.preventDefault();
  const button = document.querySelector("#save-grade-button");
  const status = document.querySelector("#grade-save-status");
  const students = [];
  document.querySelectorAll(".student-settings").forEach(fieldset => {
    const get = name => fieldset.querySelector("[name=" + name + "]").value;
    students.push({
      student_id: fieldset.dataset.student,
      academic_year: get("academic_year"),
      semester: get("semester"),
      grade: get("grade"),
      chinese_textbook: get("chinese_textbook"),
      math_textbook: get("math_textbook"),
      english_textbook: get("english_textbook"),
    });
  });
  await saveSetting(button, status, "/api/settings/grades", "PUT", {students},
    () => "两位学生的年级及教材版本已保存。");
});

document.querySelector("#save-routing").addEventListener("click", async event => {
  await saveSetting(event.currentTarget, document.querySelector("#routing-status"),
    "/api/settings/routing", "PUT", {
      vision_primary: document.querySelector("#vision-primary").value,
      vision_fallback: document.querySelector("#vision-fallback").value,
      material: document.querySelector("#material-model").value,
      practice: document.querySelector("#practice-model").value,
      review: document.querySelector("#review-model").value,
      audit: document.querySelector("#audit-model").value,
      quality_audit: document.querySelector("#quality-audit-model").value,
      last_resort: document.querySelector("#last-resort-model").value,
    }, () => "模型路由已保存。");
});

document.querySelector("#backup-create").addEventListener("click", async event => {
  await saveSetting(event.currentTarget, document.querySelector("#settings-result"),
    "/api/backup/create", "POST", {}, data => `备份已创建：${data.backup_path}`);
});

document.querySelector("#backup-restore").addEventListener("click", async event => {
  const backupPath = document.querySelector("#backup-path").value.trim();
  const status = document.querySelector("#settings-result");
  if (!backupPath) return setStatus(status, "请输入备份文件路径。", true);
  if (!window.confirm("确定用这份备份恢复数据库？当前数据库会先另行备份。")) return;
  const ok = await saveSetting(event.currentTarget, status, "/api/backup/restore", "POST",
    {backup_path: backupPath}, () => "数据库已恢复。");
  if (ok) {
    await loadSettings();
    await refreshTasks();
  }
});

document.querySelector("#load-review").addEventListener("click", async () => {
  const taskId = document.querySelector("#review-task-id").value.trim();
  const details = document.querySelector("#review-result");
  if (!taskId) {
    details.textContent = "请先填写任务 ID。";
    return;
  }
  const result = await api("/api/tasks/" + encodeURIComponent(taskId)).catch(() => null);
  if (!result?.success) {
    details.textContent = result?.error?.message || "无法加载任务";
    return;
  }
  const task = result.data;
  const info = {
    "任务 ID": task.task_id, "学生": studentNames[task.student_id] || task.student_id,
    "年级与学科": [task.grade, task.subject].filter(Boolean).join(" · "), "日期": task.source_date,
    "状态": stageLabel(task), "图片": `${task.image_current}/${task.image_total}`,
  };
  if (task.processing_error) {
    try { info["处理说明"] = JSON.parse(task.processing_error).message; }
    catch (_) { info["处理说明"] = task.processing_error; }
  }
  details.innerHTML = `<dl class="review-summary">${Object.entries(info).map(([label, value]) =>
    `<div><dt>${label}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl>`;
});

let clearedThrough = 0;
let logRequest = 0;
const logOutput = document.querySelector("#log-output");
const autoRefresh = document.querySelector("#log-auto-refresh");

function formatLogTimestamp(value) {
  const date = new Date(String(value).replace(" ", "T"));
  if (Number.isNaN(date.getTime())) return value;
  const pad = number => String(number).padStart(2, "0");
  const offset = -date.getTimezoneOffset();
  const sign = offset >= 0 ? "+" : "-";
  const hours = pad(Math.floor(Math.abs(offset) / 60));
  const minutes = pad(Math.abs(offset) % 60);
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}` +
    `${sign}${hours}:${minutes}`;
}

async function loadLogs() {
  const request = ++logRequest;
  const level = document.querySelector("#log-level").value;
  const url = "/api/logs?limit=500" + (level ? "&level=" + encodeURIComponent(level) : "");
  const result = await api(url).catch(() => null);
  if (!result?.success || request !== logRequest) return;
  const atBottom = logOutput.scrollHeight - logOutput.scrollTop - logOutput.clientHeight < 24;
  logOutput.textContent = result.data.filter(entry => !clearedThrough || entry.id > clearedThrough).map(entry =>
      `[${formatLogTimestamp(entry.timestamp)}] ${entry.level} ${entry.logger} ${entry.message}`
    ).join("\n");
  if (atBottom) logOutput.scrollTop = logOutput.scrollHeight;
}

document.querySelector("#log-refresh").addEventListener("click", loadLogs);
document.querySelector("#log-level").addEventListener("change", loadLogs);
document.querySelector("#log-clear-view").addEventListener("click", async () => {
  const request = ++logRequest;
  const result = await api("/api/logs?limit=1").catch(() => null);
  if (request !== logRequest) return;
  if (result?.success) clearedThrough = result.data[0]?.id || 0;
  logOutput.textContent = "";
});
autoRefresh.addEventListener("change", () => { if (autoRefresh.checked) loadLogs(); });
setInterval(() => {
  if (document.querySelector("#logs").classList.contains("active") && autoRefresh.checked) loadLogs();
}, 2000);

const refreshTasks = () => loadTasks().catch(() => {});
showPageFromUrl();
refreshTasks();
setInterval(refreshTasks, 5000);
