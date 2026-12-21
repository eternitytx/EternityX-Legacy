"use strict";

// A tree is a partition of the visible notes. Edges are a separate projection.
// Recount from leaves so a time filter or stale directory cannot inflate a total.
function memoryTree(cards, snapshot, names, project) {
  const directories = new Map(snapshot.nodes.map((x) => [x.id, x]));
  const membership = new Map(snapshot.items.map((x) => [x.id, x]));
  const nodes = new Map(),
    leaves = new Map(),
    peers = new Map();
  function branch(key, name, parent, kind, note = null) {
    if (!nodes.has(key)) {
      const row = { key, name, parent, kind, note, cards: [], children: [] };
      nodes.set(key, row);
      if (parent) parent.children.push(row);
    }
    return nodes.get(key);
  }
  const root = branch("", project, null, "");
  for (const note of cards) {
    const { id, kind } = note;
    if (leaves.has(id)) continue;
    const item = membership.get(id);
    const valid =
      item && item.revision === note.revision && note.scope === "private";
    const path = [],
      visited = new Set();
    let key = valid && item.node;
    while (key) {
      const dir = directories.get(key);
      if (!dir || visited.has(key)) {
        path.length = 0;
        break;
      }
      visited.add(key);
      path.unshift(dir);
      key = dir.parent;
    }
    let parent = branch(kind, names[kind] || kind, root, kind);
    if (path.length) {
      for (const dir of path)
        parent = branch(kind + "/dir/" + dir.id, dir.name, parent, kind);
    } else {
      // No text analysis of notes that were excluded from the directory.
      const shared = note.scope === "shared";
      const month = note.updated.slice(0, 7);
      parent = branch(
        kind + (shared ? "/shared" : "/dates"),
        shared ? "项目共享" : "按月浏览",
        parent,
        kind,
      );
      parent = branch(parent.key + "/" + month, month, parent, kind);
    }
    // A web address in the body need not hide an ordinary display title already
    // visible in the owner's list. Never copy the address itself to a branch label.
    const webTitle =
      /https?:\/\//i.test(note.body) &&
      /^[\p{L}\s·（）()_-]{2,36}$/u.test(note.title);
    const label =
      valid && item.redacted && !webTitle
        ? "已隐藏详情 · " + note.updated.slice(5, 10)
        : note.title;
    const leaf = branch("note/" + id, label, parent, kind, note);
    leaves.set(id, leaf);
    for (let node = leaf; node; node = node.parent) node.cards.push(note);
  }
  // Busy leaves get time branches. Small leaves stay one click away.
  for (const group of [...nodes.values()]) {
    if (
      group.children.length <= 28 ||
      !group.children.every((child) => child.note)
    )
      continue;
    const byMonth =
      new Set(group.cards.map((n) => n.updated.slice(0, 7))).size > 1;
    const length = byMonth ? 7 : 10;
    if (new Set(group.cards.map((n) => n.updated.slice(0, length))).size < 2)
      continue;
    const children = group.children;
    group.children = [];
    for (const leaf of children) {
      const when = leaf.note.updated.slice(0, length);
      const time = branch(group.key + "/time/" + when, when, group, group.kind);
      time.cards.push(leaf.note);
      time.children.push(leaf);
      leaf.parent = time;
    }
  }
  for (const node of nodes.values()) {
    node.children.sort(
      (a, b) =>
        b.cards.length - a.cards.length ||
        b.cards[0].updated.localeCompare(a.cards[0].updated) ||
        a.key.localeCompare(b.key),
    );
  }
  const seen = new Set();
  const linked = new Set();
  function link(a, b, status, kind, relation) {
    if (a === b || !leaves.has(a) || !leaves.has(b)) return;
    const key = [a, b].sort().join("/");
    // Suppress generic hints for a pair with stronger evidence. Preserve
    // distinct, directed statements such as citations or dependencies.
    if (linked.has(key) && (kind === "reviewed_relation" ||
        (status === "inferred" && kind === "same_topic"))) return;
    linked.add(key);
    const pair = key + "/" + status + "/" + kind;
    if (seen.has(pair)) return;
    seen.add(pair);
    for (const [from, to] of [
      [a, b],
      [b, a],
    ]) {
      if (!peers.has(from)) peers.set(from, []);
      peers
        .get(from)
        .push({ node: leaves.get(to), status, kind, relation, outgoing: from === a });
    }
  }
  for (const note of cards)
    for (const target of note.related || [])
      link(note.id, target, "explicit", "related");
  const order = ["explicit", "confirmed", "accepted", "automatic", "inferred"];
  const priority = e => e.kind === "same_topic" && e.status === "inferred" ? order.length : order.indexOf(e.status);
  for (const edge of [...snapshot.edges].sort((x,y) => priority(x) - priority(y))) {
    const a = leaves.get(edge.source)?.note,
      b = leaves.get(edge.target)?.note;
    if (
      a &&
      b &&
      a.revision === edge.source_revision &&
      b.revision === edge.target_revision &&
      order.includes(edge.status) &&
      (!["automatic","accepted"].includes(edge.status) ||
        (edge.kind === "reviewed_relation" && a.scope === "private" &&
         b.scope === "private" && a.owner === b.owner && a.owner === store.user))
    )
      link(a.id, b.id, edge.status, edge.kind, edge.relation);
  }
  return { nodes, leaves, peers, root };
}

const branches = (() => {
  const empty = { nodes: [], items: [], edges: [] };
  let snapshot = empty,
    loadedFor,
    treeSnapshot,
    treeUntil,
    request,
    observer,
    tree,
    current,
    parentKey = "",
    targets = [],
    offset = 0;
  let state = "",
    selectedKey = "",
    entries = [],
    pageSize = 8;
  const relationNames = {
    same_topic: "同主题",
    semantic_cross: "跨项目关联",
    semantic_dependency: "项目依赖",
    semantic_project: "项目归属",
    semantic_fact: "事实关联",
    duplicate: "重复",
    related: "关联",
    conflict: "冲突",
    agrees: "一致",
    supersedes: "取代",
    supports: "支持",
    based_on: "基于",
    depends_on: "依赖",
    cites: "引用",
    possible_replacement: "可能替代",
    verifies: "验证",
    same_evidence: "同证据",
    stage_context: "不同阶段",
  };
  function relationLabel(edge) {
    const status = {
      explicit: "已记录",
      confirmed: "已确认",
      accepted: "本人已采纳",
      automatic: "SOTA 自动关联",
      inferred: "推断 · 待核对",
    }[edge.status];
    const semantic = {theme:"共同主题", supplement:"相互补充", duplicate:"疑似重复", cross:"跨项目参考"};
    const verb = edge.status === "automatic" ? semantic[edge.relation] || "语义关联" : relationNames[edge.kind] || "相关";
    const directed = [
      "supersedes",
      "based_on",
      "depends_on",
      "semantic_dependency",
      "cites",
      "possible_replacement",
      "verifies",
    ].includes(edge.kind);
    return (
      (directed ? (edge.outgoing ? "→ " : "← ") : "") + verb + " · " + status
    );
  }
  // Routes replace the DOM. Keep one projection and its in-flight requests
  // only while the same authenticated Studio state owns them.
  function leave(reset = false) {
    observer?.disconnect();
    observer = undefined;
    window.recallNetwork?.detach();
    if (reset || loadedFor !== store || state === "failed" || window.recallNetwork?.failed)
      invalidate(reset);
  }
  function invalidate(reset = false) {
    window.recallNetwork?.reset(reset);
    loadedFor = request = tree = treeSnapshot = current = undefined;
    snapshot = empty;
    state = selectedKey = "";
    if (reset) parentKey = "";
    targets = [];
    entries = [];
    offset = 0;
  }
  function resume() {
    if (state === "failed" || window.recallNetwork?.failed) invalidate();
    return !!store && loadedFor === store;
  }
  function focus(key = "") {
    parentKey = key;
    offset = dx = dy = 0;
    zoom = 1;
  }
  function prepare() {
    if (loadedFor !== store) {
      loadedFor = store;
      treeSnapshot = undefined;
      state = "loading";
      snapshot = empty;
      const ticket = (request = {});
      const live = () => ticket === request && loadedFor === store;
      api("studio/caretaker", { op: "graph.snapshot" }, "POST", live)
        .then((data) => {
          if (!live()) return;
          if (
            !data ||
            !["nodes", "items", "edges"].every((k) => Array.isArray(data[k]))
          )
            throw Error();
          snapshot = data;
          state = "ready";
        })
        .catch(() => {
          if (live()) state = "failed";
        })
        .finally(() => {
          if (!live() || !$("#graph")) return;
          const search = document.activeElement?.closest(".net-bar input");
          const typing =
            $('[data-field-action="category"]') === document.activeElement;
          const pos = typing ? document.activeElement.selectionStart : null;
          const keyboard = document.activeElement?.closest("#map");
          render(true);
          if (search) $("#graph.net input")?.focus({preventScroll:true});
          else if (typing) {
            const input = $('[data-field-action="category"]');
            input?.focus({ preventScroll: true });
            input?.setSelectionRange(pos, pos);
          } else if (keyboard) $("#map .node")?.focus({ preventScroll: true });
        });
    }
    if (treeSnapshot !== snapshot || treeUntil !== until) {
      tree = memoryTree(active(), snapshot, kinds, store.project);
      treeSnapshot = snapshot;
      treeUntil = until;
    }
    if(window.recallNetwork?.enabled) {
      observer?.disconnect();
      window.recallNetwork.prepare(tree,snapshot,state,relationLabel);
    }
    const leaf = tree.leaves.get(idx);
    let parent = tree.nodes.get(parentKey);
    if (!parent || parent.kind !== category)
      parent = tree.nodes.get(category) || tree.root;
    if (leaf && !parent.cards.includes(leaf.note)) parent = leaf.parent;
    // The temporary tree has no directory IDs until the snapshot arrives.
    // Keep the selected path across list navigation, then recheck its scope.
    if (state !== "loading" || !parentKey.startsWith(category + "/dir/")) parentKey = parent.key;
    const peers = tree.peers.get(idx) || [];
    current = leaf ? (peers.length ? leaf : leaf.parent) : parent;
    entries = peers.length ? peers : current.children.map((node) => ({ node }));
    const key = current.key + "/" + idx;
    if (selectedKey !== key) {
      selectedKey = key;
      offset =
        leaf && !peers.length ? Math.max(0, current.children.indexOf(leaf)) : 0;
      dx = dy = 0;
      zoom = 1;
    }
  }
  function selected() {
    return tree?.nodes.get(parentKey) || tree?.nodes.get(category);
  }
  function directory() {
    // Only the opaque atlas identifier may survive a reload.
    return parentKey.match(/^[a-z]+\/dir\/([0-9a-f]{32})(?:\/|$)/)?.[1];
  }
  function trail(node) {
    const path = [];
    for (let i = node; i; i = i.parent) path.unshift(i);
    return path;
  }
  function open(node) {
    if (!node) return;
    if (node.note) return jump(node.note.id, true);
    categoryQuery = "";
    selectCategory(node.kind, node.key);
  }
  function relations(id) {
    const edges = tree?.peers.get(id) || [];
    const hint =
      state === "failed"
        ? "推断关系暂不可用"
        : state === "loading"
          ? "正在读取关系…"
          : "当前范围内暂无关联";
    return `<section class="block"><h3>关联记忆 <small>${edges.length}</small></h3>
    ${edges.map((e) => `<button class="item branch-peer" data-cmd="jumpGraph ${esc(e.node.note.id)}"><span class="truncate">${esc(e.node.name)}<small>${esc(relationLabel(e))}</small></span>${I("ChevronRight")}</button>`).join("") || `<p class="muted">${hint}</p>`}</section>`;
  }
  function draw() {
    const graph = $("#graph"),
      map = $("#map");
    if (!map || !current) return;
    const crumbs = trail(current);
    const width = Math.max(700, graph.clientWidth),
      height = Math.max(360, graph.clientHeight);
    const maxRows = Math.max(3, Math.min(7, Math.floor((height - 92) / 68)));
    pageSize = maxRows * 2;
    const page = Math.floor(
      Math.min(offset, Math.max(0, entries.length - 1)) / pageSize,
    );
    const visible = entries.slice(page * pageSize, (page + 1) * pageSize);
    const total = Math.ceil(entries.length / pageSize);
    const status =
      state === "loading"
        ? "正在读取目录与关系…"
        : state === "failed"
          ? "目录与关系暂不可用 · 按时间浏览"
          : current.note
            ? "实线为已记录或已确认，虚线为推断"
            : idx
              ? "暂无关联 · 显示同组记忆"
              : "实线表示分类归属";
    const bar = $(".branch-bar");
    bar.innerHTML = `<div class="branch-trail">${crumbs.map((n, i) => `<button title="${esc(n.name)}" data-path="${i}">${esc(n.name)}</button>`).join(I("ChevronRight"))}</div>
      ${total > 1 ? `<div class="branch-pages"><button aria-label="上一组" data-shift="-1" ${page ? "" : "disabled"}>${I("ChevronLeft")}</button>${page + 1} / ${total}<button aria-label="下一组" data-shift="1" ${page + 1 < total ? "" : "disabled"}>${I("ChevronRight")}</button></div>` : ""}`;
    bar.onclick = (e) => {
      const button = e.target.closest("button");
      if (!button) return;
      if (button.dataset.path !== undefined) open(crumbs[+button.dataset.path]);
      else {
        offset = (page + Number(button.dataset.shift)) * pageSize;
        dx = dy = 0;
        zoom = 1;
        draw();
      }
    };
    $(".branch-key").textContent = status;
    const seen = new Set([current, ...entries.map((e) => e.node)]);
    function previews(entry) {
      if (!current.note) return entry.node.children.map((node) => ({ node }));
      return (tree.peers.get(entry.node.note.id) || []).filter(
        (e) => !seen.has(e.node),
      );
    }
    const layers = visible.some((x) => previews(x).length) ? 2 : 1;
    const cx = width / 2,
      cy = height / 2 - 6;
    const step = (width - 22) / (2 * layers + 1);
    const w = Math.min(186, step * (layers === 2 ? 0.78 : 0.82));
    const pos = [{ node: current, x: cx, y: cy, depth: 0 }];
    // Put neighboring groups on opposite sides. Each owns a vertical band so
    // a large category cannot cover the siblings of a smaller category.
    for (const sign of [-1, 1]) {
      const column = visible.filter((_, i) => i % 2 === (sign === 1 ? 0 : 1));
      const room = (height - 88) / column.length;
      column.forEach((entry, i) => {
        const y = cy + (i - (column.length - 1) / 2) * room;
        const mid = {
          ...entry,
          x: cx + sign * step,
          y,
          parent: pos[0],
          depth: 1,
        };
        pos.push(mid);
        const limit = Math.min(5, Math.max(1, Math.floor(room / 57)));
        const kids = previews(mid).slice(0, limit);
        kids.forEach((child, j) => {
          seen.add(child.node);
          pos.push({
            ...child,
            parent: mid,
            x: cx + sign * step * 2,
            y:
              y +
              (j - (kids.length - 1) / 2) * Math.min(room / kids.length, 84),
            depth: 2,
          });
        });
      });
    }
    targets = pos.map((p) => p.node);
    const colors = {
      preference: "var(--p)",
      experience: "var(--c)",
      entity: "var(--s)",
      fact: "var(--s)",
      event: "var(--c)",
      decision: "var(--d)",
    };
    const color = (n) => colors[n.kind] || "var(--accent)";
    const edges = pos
      .slice(1)
      .map((p) => {
        const { x, y, parent: q } = p,
          mid = (x + q.x) / 2;
        const half = (Math.sign(x - q.x) * w) / 2;
        return `<path d="M ${q.x + half} ${q.y} C${mid} ${q.y} ${mid} ${y} ${x - half} ${y}" data-edge="${p.status || "branch"}" stroke="${color(p.node)}" opacity=".65" fill="none" stroke-width="1.6" ${p.status === "inferred" ? 'stroke-dasharray="5 4"' : p.status === "automatic" ? 'stroke-dasharray="2 3"' : ""}/>`;
      })
      .join("");
    const canvas = document.createElement("canvas").getContext("2d");
    canvas.font = '550 14px -apple-system,"PingFang SC",sans-serif';
    function shorten(label, space) {
      let text = "";
      for (const c of label) {
        if (canvas.measureText(text + c + "…").width > space) return text + "…";
        text += c;
      }
      return text;
    }
    const nodes = pos
      .map((p, i) => {
        const n = p.node,
          hot = i === 0 || n.note?.id === idx;
        const label = n.name || "未命名记忆";
        const sub = p.status
          ? relationLabel(p)
          : n.note
            ? kinds[n.kind] + " · " + fmt(n.note.updated).split(" ")[0]
            : n.cards.length +
              " 条" +
              (n.children.length > 1
                ? " · " + n.children.length + " 个分支"
                : "");
        const h = i === 0 ? 60 : 48,
          tone = color(n);
        return `<g class="node branch-node${hot ? " current" : ""}" transform="translate(${p.x} ${p.y})" tabindex="0" role="button" aria-label="${esc(label + "，" + sub)}" aria-pressed="${hot}" data-node="${esc(n.key)}" data-level="${p.depth}" data-target="${i}" style="color:${tone}">
        <title>${esc(label + " · " + sub)}</title>
        <rect class="target" x="${-w / 2}" y="${-h / 2}" width="${w}" height="${h}" rx="${theme === "a" ? 18 : 10}" stroke="${tone}"/>
        <text y="-3" text-anchor="middle">${esc(shorten(label, w - 15))}</text>
        <text class="branch-sub" y="15" text-anchor="middle">${esc(shorten(sub, w - 8))}</text>
      </g>`;
      })
      .join("");
    map.setAttribute("viewBox", `0 0 ${width} ${height}`);
    map.innerHTML = `<g id="world">${edges}${nodes}</g>`;
    move();
  }
  function mount() {
    observer?.disconnect();
    draw();
    observer = new ResizeObserver(draw);
    observer.observe($("#graph"));
  }
  function activate(index) {
    const target = targets[index];
    if (!target) return;
    if (target === current) open(target.parent || tree.root);
    else open(target);
  }
  return { leave, invalidate, resume, focus, prepare, selected, directory, mount, activate, relations };
})();
