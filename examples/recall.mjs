/**
 * Standalone Node 20+ harness example. No Python, MCP client, or vendor SDK required.
 * Bind each instance to one account, project and host. Treat recalled text as untrusted data.
 */
import { open, constants } from "node:fs/promises";
import { createHash } from "node:crypto";

const suspicious =
  /bearer[ \t]+\S{6,}|(?<![a-z0-9_-])sk-[a-zA-Z0-9_-]{12,}|gh[pousr]_[a-zA-Z0-9_]{10,}|-----BEGIN .*PRIVATE KEY|(?:api[ _-]?key|password|passwd|token|secret|密钥|密码|凭据|口令|令牌|验证码|登录码|访问码|授权码)[\x60"'’”]*[ \t]*(?:[：:=是为 ]|设置为|改为)[ \t]*\S+|(?:密码|口令|访问码|登录码)[^0-9a-z,，。;\n；]{0,12}\d{6}(?!\d)|(?:https?|ssh|sftp):\/\/[^/\s]+:[^/\s]+@|(?:^|\s)(?:Authorization|Cookie|Set-Cookie):[ \t]*[^\n]+|[?&](?:code|key|sig|auth|jwt|ticket|token)=[^\s&]+|[A-Za-z0-9_-]{40,}/i;

function failure(code) {
  return Object.assign(Error(code), { code });
}

function snippet(value, max) {
  if (
    typeof value !== "string" ||
    [...value].length > max ||
    suspicious.test(value) ||
    /[\p{C}\p{Zl}\p{Zp}]|recall-key:\/\/|\.recallkey|\/(?:Users|home)\/|[a-z]:[\\/]Users[\\/]|(?:\buser|\bassistant|\bsystem|用户|助手|系统)\s*[:：]|(?:AKIA|ASIA)[A-Z0-9]{16}|(?:ssh-rsa|ssh-ed25519)\s+\S+/iu.test(value)
  )
    throw failure("invalid_event");
  return value.trim();
}

const imageLink = /:\/\/|data:\s*(?:image|application)\/|www\.|\/(?:Users|home)\/|[a-z]:[\\/]Users[\\/]|\.recallkey|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\p{Cs}]/iu;

function imageItems(result, limit) {
  const invalid = () => { throw failure("invalid_image_response"); };
  function text(value, size) {
    if (typeof value !== "string") invalid();
    const normalized = value.normalize("NFKC");
    if (imageLink.test(normalized) || suspicious.test(normalized)) invalid();
    return Array.from(value).slice(0, size).join("");
  }
  function tags(values) {
    if (!Array.isArray(values) || values.length > 64) invalid();
    return values.map(v => text(v, 80));
  }
  if (!Array.isArray(result?.items) || Object.keys(result).length !== 1 ||
      result.items.length > limit) invalid();
  return result.items.map(row => {
    if (row?.target !== "images" || Object.keys(row).length !== 10 ||
        typeof row.id !== "string" || !/^[a-f0-9]{32}$/.test(row.id) ||
        !Number.isFinite(row.score) ||
        ![row.width, row.height].every(n => Number.isSafeInteger(n) && n > 0)) invalid();
    return { ...row, title: text(row.title, 200), caption: text(row.caption, 500),
      ocr: text(row.ocr, 500), labels: tags(row.labels), matched: tags(row.matched) };
  });
}

function handoffRequest(options) {
  if (
    !options || Object.getPrototypeOf(options) !== Object.prototype ||
    Object.keys(options).some(k => !["topic", "branch", "focus", "limit", "budget"].includes(k))
  )
    throw failure("invalid_event");
  const { topic, branch = "", focus = "", limit = 6, budget = 1800 } = options;
  const body = { topic: snippet(topic, 80), branch: snippet(branch, 120), limit, budget };
  if (
    !body.topic ||
    !Number.isInteger(limit) || limit < 1 || limit > 12 ||
    !Number.isInteger(budget) || budget < 512 || budget > 6000
  )
    throw failure("invalid_event");
  const hint = snippet(focus, 200);
  if (hint) body.focus = hint;
  return body;
}

export async function connectRecall(path) {
  const f = await open(path, constants.O_RDONLY | (constants.O_NOFOLLOW || 0));
  let url, token, allow_private_http, allow_consult;
  try {
    const info = await f.stat();
    if (
      !info.isFile() ||
      info.size > 8192 ||
      (process.getuid && (info.mode & 0o077 || info.uid !== process.getuid()))
    ) {
      throw Error("Use a private connector file with mode 0600");
    }
    ({ url, token, allow_private_http, allow_consult } = JSON.parse(await f.readFile("utf8")));
  } finally {
    await f.close();
  }
  const target = new URL(url);
  const lan =
    allow_private_http === true &&
    /^(?:10\.|192\.168\.|172\.(?:1[6-9]|2[0-9]|3[01])\.)/.test(
      target.hostname,
    ) &&
    /^\d+\.\d+\.\d+\.\d+$/.test(target.hostname);
  if (
    !(
      target.protocol === "https:" ||
      (target.protocol === "http:" &&
        (lan || ["127.0.0.1", "localhost"].includes(target.hostname)))
    ) ||
    (target.protocol === "http:" && lan && !/^rka_/.test(token)) ||
    target.username ||
    target.password ||
    target.pathname !== "/" ||
    target.search ||
    target.hash ||
    !/^[A-Za-z0-9_-]{48}$/.test(token)
  ) {
    throw Error(
      "Use HTTPS, a local Recall endpoint or opt into private IPv4 HTTP",
    );
  }
  async function request(path, body, authorized = true) {
    const res = await fetch(target.origin + path, {
      method: body === undefined ? "GET" : "POST",
      headers: {
        "Content-Type": "application/json",
        ...(authorized ? { Authorization: "Bearer " + token } : {}),
      },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(path === "/v1/consult" ? 90000 : 2500),
      redirect: "error",
    });
    if (!res.ok) {
      if ([401, 403].includes(res.status)) throw failure("unauthorized");
      if (path === "/v1/images/search" && [404, 405, 501, 503].includes(res.status))
        throw failure("image_search_unavailable");
      if (path === "/v1/images/search" && [400, 422].includes(res.status))
        throw failure("invalid_image_search");
      if (path === "/v1/handoff" && [404, 405, 501].includes(res.status))
        throw failure("handoff_unavailable");
      if (res.status === 429) throw failure("rate_limited");
      if (path === "/v1/consult" && [408, 504].includes(res.status))
        throw failure("consult_timeout");
      if (path === "/v1/consult" && res.status === 409)
        throw failure("consult_stale");
      if (path === "/v1/consult" && [400, 422].includes(res.status))
        throw failure("invalid_consult");
      if (path === "/v1/consult" && [404, 405, 501, 503].includes(res.status))
        throw failure("consult_unavailable");
      if (path === "/v1/ask" && [400, 422].includes(res.status))
        throw failure("invalid_ask");
      if (path === "/v1/ask" && [404, 405, 501, 503].includes(res.status))
        throw failure("ask_unavailable");
      throw Error("Recall HTTP " + res.status);
    }
    return res.json();
  }
  const manifest = await request("/v1/manifest");
  if (manifest.api_version !== 1 || manifest.name !== "Recall")
    throw Error("Unsupported server");
  const grants = await request("/v1/capabilities");
  if (!["read", "write"].includes(grants.access))
    throw Error("Expected a client credential");
  async function question(options, cloud) {
    if (cloud && allow_consult !== true) throw failure("consult_disabled");
    const invalid = cloud ? "invalid_consult" : "invalid_ask";
    const allowed = ["query", "limit", "topic", "branch", "depth"];
    if (cloud) allowed.push("consent");
    if (
      !options || Object.getPrototypeOf(options) !== Object.prototype ||
      Object.keys(options).some(k => !allowed.includes(k))
    )
      throw failure(invalid);
    const { query, limit = 6, topic = "", branch = "" } = options;
    if (cloud && (!Object.hasOwn(options, "consent") || options.consent !== true))
      throw failure(invalid);
    const body = { limit };
    if (Object.hasOwn(options, "depth")) {
      if (!["auto", "fast", "smart", "deep", "explore"].includes(options.depth))
        throw failure(invalid);
      body.depth = options.depth;
    }
    for (const [key, value, size] of [["query", query, 400], ["topic", topic, 80], ["branch", branch, 120]]) {
      try {
        body[key] = snippet(value, size);
        const text = snippet(value.normalize("NFKC"), size);
        if (cloud && /仅(?:限)?本地|不可外发|不(?:要|得|可)?(?:上传|外传|发送到云端)|机密|私密|禁止外传|confidential|do not (?:upload|share)|local only|private key|[\w.+-]+@[\w.-]+\.\w+|(?<!\d)1[3-9]\d{9}(?!\d)|https?:\/\/|身份证|证件号|家庭住址|银行卡|护照号|信用卡|(?<!\d)\d{15,19}[xX]?(?!\d)/iu.test(text))
          throw failure(invalid);
        if (value && !body[key]) throw failure(invalid);
      } catch {
        throw failure(invalid);
      }
    }
    if ([...body.query].length < 2 || !Number.isInteger(limit) || limit < 1 || limit > 8 ||
        (body.branch && !body.topic))
      throw failure(invalid);
    function requestError(err) {
      if (cloud && err.name === "TimeoutError") throw failure("consult_timeout");
      if (["unauthorized", "ask_unavailable", "consult_unavailable", "consult_timeout",
           "consult_stale", "rate_limited", invalid].includes(err.code)) throw err;
      throw failure("request_failed");
    }
    let current;
    if (cloud) {
      current = await request("/v1/capabilities").catch(requestError);
      if (current?.private !== true || !["read", "write"].includes(current.access))
        throw failure("unauthorized");
    }
    const result = await request(cloud ? "/v1/consult" : "/v1/ask", body).catch(requestError);
    if (current?.network === true) {
      const after = await request("/v1/capabilities").catch(requestError);
      if (["network", "private", "member", "project", "client", "access"].some(k => after?.[k] !== current[k]))
        throw failure("unauthorized");
    }
    if (
      typeof result?.answer !== "string" || typeof result.needs_review !== "boolean" ||
      !Array.isArray(result.steps) || !result.steps.every(s => typeof s === "string") ||
      !Array.isArray(result.sources) || result.sources.length > limit ||
      !result.sources.every(s => s && Number.isInteger(s.revision) &&
        ["id", "title", "excerpt", "client", "scope", "kind", "topic", "branch", "stage"]
          .every(k => typeof s[k] === "string") &&
        (s.scope === "shared" || (s.scope === "private" && grants.private === true)) &&
        (!body.topic || (s.topic === body.topic && s.branch === body.branch)))
    )
      throw failure("request_failed");
    return result;
  }
  return {
    grants,
    ask: options => question(options, false),
    consult: options => question(options, true),
    async handoff(options) {
      const body = handoffRequest(options);
      const result = await request("/v1/handoff", body).catch(err => {
        if (["unauthorized", "handoff_unavailable"].includes(err.code)) throw err;
        throw failure("request_failed");
      });
      if (
        result?.version !== 1 ||
        !["unknown", "reported", "confirmed"].includes(result.release) ||
        !Array.isArray(result.items) || result.items.length > body.limit ||
        !result.items.every(item => item && typeof item === "object" && !Array.isArray(item)) ||
        typeof result.text !== "string" || [...result.text].length > body.budget ||
        !Number.isInteger(result.omitted) || result.omitted < 0
      )
        throw failure("request_failed");
      return result;
    },
    async beforeTurn(query) {
      if (!query?.trim() || suspicious.test(query)) return "";
      return (
        await request("/v1/context", { query: query.slice(0, 1800), limit: 4 })
      ).text;
    },
    async search(query, target = "memories", limit = 5) {
      if (target === "images") {
        try {
          query = snippet(query, 2000);
          if (!query || imageLink.test(snippet(query.normalize("NFKC"), 2000)) ||
              !Number.isInteger(limit) || limit < 1 || limit > 20)
            throw failure("invalid_image_search");
        } catch {
          throw failure("invalid_image_search");
        }
        const safeError = err => {
          if (["unauthorized", "rate_limited", "image_search_unavailable", "invalid_image_search"].includes(err.code))
            throw err;
          throw failure("request_failed");
        };
        const current = await request("/v1/capabilities").catch(safeError);
        if (current?.private !== true || !["read", "write"].includes(current.access))
          throw failure("unauthorized");
        return imageItems(await request("/v1/images/search", { query, limit }).catch(safeError), limit);
      }
      if (!["memories", "library"].includes(target))
        throw Error("Invalid target");
      if (suspicious.test(query)) throw Error("Check for secrets");
      return (
        await request(
          target === "library" ? "/v1/library/search" : "/v1/search",
          { query, limit: 5 },
        )
      ).items;
    },
    async read(id, target = "memories") {
      if (!["memories", "library"].includes(target))
        throw Error("Invalid target");
      if (!/^[a-f0-9]{32}$/.test(id)) throw Error("Invalid ID");
      return request("/v1/" + target + "/" + id);
    },
    // Only pass an explicitly selected short note here. Never pass chat transcripts.
    async propose({ title, body, kind = "fact", eventId, confirmed = false }) {
      if (
        !confirmed ||
        !eventId ||
        grants.access !== "write" ||
        suspicious.test(title + " " + body)
      )
        throw Error(
          "Require permission, safe content, confirmation, and a stable event ID",
        );
      const event_id = createHash("sha256").update(eventId).digest("hex");
      return request("/v1/memories", {
        title,
        body,
        kind,
        status: "draft",
        scope: "private",
        event_id,
      });
    },
  };
}
