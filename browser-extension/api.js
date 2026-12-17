// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
import "./ui-contract.js";

const API_BASE = "http://127.0.0.1:18765";
const REQUEST_TIMEOUT_MS = 30000;
const {errorInfo} = globalThis.FoilPageContract;

export class LocalApiError extends Error {
  constructor(message, { code = "local_api_error", status = 0, detail = "", retryable } = {}) {
    super(message);
    const info = errorInfo(code, status, retryable);
    this.name = "LocalApiError";
    this.code = info.code;
    this.category = info.category;
    this.status = status;
    this.detail = detail;
    this.retryable = info.retryable;
  }
}

async function fetchWithTimeout(url, options = {}, timeoutMs = REQUEST_TIMEOUT_MS) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } catch (error) {
    if (error?.name === "AbortError") {
      throw new LocalApiError("FoilPage 响应超时，请切回桌面端确认程序未卡住后再试", {
        code: "local_api_timeout", detail: error?.name || "AbortError",
      });
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

export async function getToken() {
  const { localApiToken = "" } = await chrome.storage.local.get("localApiToken");
  return localApiToken.trim();
}

export async function setToken(value) {
  await chrome.storage.local.set({ localApiToken: String(value || "").trim() });
}

export async function health() {
  let response;
  try {
    response = await fetchWithTimeout(`${API_BASE}/health`, { cache: "no-store" });
  } catch (error) {
    if (error instanceof LocalApiError) throw error;
    throw new LocalApiError("未检测到运行中的 FoilPage，请先打开电脑上的 FoilPage 应用", {
      code: "local_api_unavailable", detail: error?.name || "NetworkError",
    });
  }
  if (!response.ok) {
    throw new LocalApiError("端口 18765 已被本机其他程序占用，FoilPage 本地服务未能接管；请关闭冲突程序后重启 FoilPage", {
      code: "local_api_port_conflict",
      status: response.status,
      retryable: true,
    });
  }
  const data = await response.json().catch(() => ({}));
  if (data.service !== "VideoToArticle" || data.api_version !== "1") {
    throw new LocalApiError("端口 18765 已被本机其他程序占用，请关闭冲突程序后打开或重启 FoilPage", {
      code: "local_api_port_conflict",
      status: response.status,
      retryable: true,
    });
  }
  return data;
}

export async function pair() {
  let response;
  try {
    response = await fetchWithTimeout(`${API_BASE}/v1/pair`, {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: "{}"
    });
  } catch (error) {
    if (error instanceof LocalApiError) throw error;
    throw new LocalApiError("未检测到运行中的 FoilPage，请先打开电脑上的 FoilPage 应用", {
      code: "local_api_unavailable", detail: error?.name || "NetworkError",
    });
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new LocalApiError(data?.error?.message || `配对未成功（状态 ${response.status}），请在桌面端允许连接后重试`, {
    code: data?.error?.code, status: response.status, retryable: data?.error?.retryable,
  });
  if (typeof data.token !== "string" || data.token.length < 32) {
    throw new Error("配对凭据异常，请在 FoilPage「浏览器」页点击「重新配对」后再试");
  }
  await setToken(data.token);
  return data;
}

export async function setup() {
  let response;
  try {
    response = await fetchWithTimeout(`${API_BASE}/v1/setup`, {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        launch_at_startup: true,
        background_mode: true,
        worker_auto_start: true
      })
    });
  } catch (error) {
    if (error instanceof LocalApiError) throw error;
    throw new LocalApiError("请先打开电脑上的 FoilPage 应用，再回来完成连接", {
      code: "local_api_unavailable", detail: error?.name || "NetworkError",
    });
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new LocalApiError(data?.error?.message || `连接配置未完成（状态 ${response.status}）`, {
    code: data?.error?.code, status: response.status, retryable: data?.error?.retryable,
  });
  if (typeof data.token !== "string" || data.token.length < 32) {
    throw new Error("配对凭据异常，请在 FoilPage「浏览器」页点击「重新配对」后再试");
  }
  await setToken(data.token);
  return data;
}

export async function request(path, options = {}, timeoutMs = REQUEST_TIMEOUT_MS) {
  const token = await getToken();
  if (!token) throw new LocalApiError("请先填写连接令牌", { code: "local_api_token_missing" });
  let response;
  try {
    response = await fetchWithTimeout(`${API_BASE}${path}`, {
      ...options,
      cache: "no-store",
      headers: {
        "Authorization": `Bearer ${token}`,
        "Content-Type": "application/json",
        ...(options.headers || {})
      }
    }, timeoutMs);
  } catch (error) {
    if (error instanceof LocalApiError) throw error;
    throw new LocalApiError("FoilPage 连接已中断，请确认桌面端正在运行", {
      code: "local_api_unavailable",
      detail: error?.message || error?.name || "NetworkError",
    });
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const structuredError = data?.error && typeof data.error === "object" && typeof data.error.code === "string";
    if (response.status === 404 && !structuredError) {
      throw new LocalApiError("端口 18765 已被本机其他程序占用，FoilPage 本地服务未能接管；请关闭冲突程序后重启 FoilPage", {
        code: "local_api_port_conflict",
        status: 404,
        detail: typeof data?.error === "string" ? data.error : "",
        retryable: true,
      });
    }
    throw new LocalApiError(
      data?.error?.message || `本地服务请求失败（HTTP ${response.status}）`,
      {
        code: data?.error?.code || "local_api_http_error",
        status: response.status,
        detail: data?.error?.message || "",
        retryable: data?.error?.retryable,
      },
    );
  }
  return data;
}

export function supportedUrl(value) {
  try {
    const host = new URL(value).hostname.toLowerCase();
    return ["bilibili.com", "b23.tv", "douyin.com", "youtube.com", "youtu.be", "x.com", "twitter.com"]
      .some((domain) => host === domain || host.endsWith(`.${domain}`));
  } catch {
    return false;
  }
}
