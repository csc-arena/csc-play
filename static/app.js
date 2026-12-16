"use strict";

const COLS = "ABCDEFGHIJKLMNO";
const LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ?";
const VALUES = [1, 3, 3, 2, 1, 4, 2, 4, 1, 8, 5, 1, 3, 1, 1, 3, 10, 1, 1, 1, 1, 4, 4, 8, 4, 10, 0];
const PREMIUMS = [
  "T..d...T...d..T", ".D...t...t...D.", "..D...d.d...D..", "d..D...d...D..d",
  "....D.....D....", ".t...t...t...t.", "..d...d.d...d..", "T..d...D...d..T",
  "..d...d.d...d..", ".t...t...t...t.", "....D.....D....", "d..D...d...D..d",
  "..D...d.d...D..", ".D...t...t...D.", "T..d...T...d..T",
];
const PREMIUM = {
  T: ["tw", "Triple word"], D: ["dw", "Double word"],
  t: ["tl", "Triple letter"], d: ["dl", "Double letter"],
};
const ID_KEY = "csc-play-game";
const $ = (id) => document.getElementById(id);
const board = $("board");
const rack = $("rack");
const cells = [];
const tracker = new Map();
const pending = new Map();
const toExchange = new Set();

let game = null;
let tiles = [];
let opponents = [];
let selected = null;
let exchangeMode = false;
let blankTarget = null;
let boardFocus = 7 * 15 + 7;
let validation = null;
let validateTimer = null;
let validateRequest = null;
let busy = "";
let actionHint = "";
let dragged = null;
let highlightedDrop = null;
let touchDrag = null;

function node(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = text;
  return item;
}

function button(text, className) {
  const item = node("button", className, text);
  item.type = "button";
  return item;
}

function renderTile(item, letter, blank) {
  item.replaceChildren(node("span", "tile-letter", letter),
    node("sub", "tile-value", VALUES[LETTERS.indexOf(blank ? "?" : letter)]));
}

function initBoard() {
  const grid = document.createDocumentFragment();
  grid.append(node("span", "axis corner"));
  for (const label of COLS) grid.append(node("span", "axis", label));
  for (let row = 0; row < 15; row++) {
    grid.append(node("span", "axis", row + 1));
    for (let col = 0; col < 15; col++) {
      const cell = button("", "board-cell");
      const index = row * 15 + col;
      cell.dataset.index = index;
      cell.tabIndex = index === boardFocus ? 0 : -1;
      cells.push(cell);
      grid.append(cell);
    }
  }
  board.append(grid);
}

function initTracker() {
  for (const letter of LETTERS) {
    const item = node("span", "", letter);
    const count = node("small");
    item.append(count);
    $("tracker").append(item);
    tracker.set(letter, {item, count});
  }
}

async function api(path, {data, method = data === undefined ? "GET" : "POST", signal} = {}) {
  const headers = data === undefined ? undefined : {"Content-Type": "application/json"};
  const response = await fetch(path, {method, headers, signal, body: data === undefined ? undefined : JSON.stringify(data)});
  const payload = await response.json().catch(() => null);
  if (!response.ok || !payload) throw new Error(payload?.error || "CSC Play is unavailable. Try again.");
  return payload;
}

function gamePath(action = "") {
  return "/api/games/" + game.id + (action ? "/" + action : "");
}

function savedGameId(id) {
  try {
    if (id !== undefined) localStorage.setItem(ID_KEY, id);
    return localStorage.getItem(ID_KEY);
  } catch {
    return null;
  }
}

function showNotice(message = "") {
  $("notice").textContent = message;
  $("notice").hidden = !message;
}

function editable() {
  return !!game && game.status === "active" && game.current_player === "human" && !busy;
}

function cancelValidation() {
  clearTimeout(validateTimer);
  validateRequest?.abort();
  validateRequest = null;
  validation = null;
}

function setGame(state) {
  game = state;
  tiles = Array.from(game.human_rack, (letter, id) => ({letter, id}));
  pending.clear();
  toExchange.clear();
  selected = null;
  exchangeMode = false;
  actionHint = "";
  cancelValidation();
  savedGameId(state.id);
  renderGame();
}

function renderBoard() {
  const lastEngine = game?.history.slice().reverse().find((move) => move.player === "engine");
  const fresh = new Set(lastEngine?.placements.map(({row, col}) => row * 15 + col));
  for (const [index, cell] of cells.entries()) {
    const row = Math.floor(index / 15), col = index % 15;
    const square = COLS[col] + (row + 1);
    const premium = PREMIUM[PREMIUMS[row][col]];
    const center = row === 7 && col === 7;
    const draft = pending.get(index);
    const played = game?.board[row][col] || ".";
    cell.className = "board-cell";
    cell.setAttribute("aria-disabled", String(!editable() || exchangeMode || played !== "."));
    if (draft || played !== ".") {
      const blank = draft ? draft.tile === "?" : played !== played.toUpperCase();
      const letter = draft ? draft.assigned || draft.tile : played.toUpperCase();
      cell.classList.add("tile");
      if (blank) cell.classList.add("blank");
      if (draft) cell.classList.add(draft.hinted ? "hinted" : "pending");
      if (fresh.has(index) && !draft) cell.classList.add("fresh");
      const state = draft ? (draft.hinted ? "Hint: " : "Pending: ") : (fresh.has(index) ? "Engine played: " : "");
      renderTile(cell, letter, blank);
      cell.setAttribute("aria-label", square + ", " + state + (blank ? "blank as " : "") + letter);
    } else {
      if (premium) cell.classList.add("premium-" + premium[0]);
      if (center) cell.classList.add("center");
      cell.textContent = center ? "★" : (premium?.[0].toUpperCase() || "");
      cell.setAttribute("aria-label", square + (center ? ", center, double word" : (premium ? ", " + premium[1] : "")));
    }
  }
}

function usedTiles() {
  return new Set(Array.from(pending.values(), ({id}) => id));
}

function renderRack() {
  const content = document.createDocumentFragment();
  const focused = document.activeElement?.dataset.tileId;
  const used = usedTiles();
  for (let slot = 0; slot < 7; slot++) {
    const tile = tiles[slot];
    if (!tile || used.has(tile.id)) {
      content.append(node("span", "rack-slot"));
      continue;
    }
    const item = button("", "rack-tile");
    item.dataset.tileId = tile.id;
    item.disabled = !editable();
    item.draggable = editable() && !exchangeMode;
    item.setAttribute("aria-pressed", String(exchangeMode ? toExchange.has(tile.id) : selected === tile.id));
    const description = tile.letter === "?" ? "Blank tile, 0 points" : tile.letter + ", " + VALUES[LETTERS.indexOf(tile.letter)] + " points";
    item.setAttribute("aria-label", description);
    renderTile(item, tile.letter, tile.letter === "?");
    content.append(item);
  }
  rack.replaceChildren(content);
  if (focused !== undefined) rack.querySelector('[data-tile-id="' + focused + '"]')?.focus();
}

function renderControls() {
  const canPlay = editable();
  const score = validation?.valid ? " · " + validation.score : "";
  $("play").textContent = "Play" + score;
  $("play").disabled = !canPlay || exchangeMode || !validation?.valid;
  $("recall").disabled = !canPlay || (!pending.size && !toExchange.size);
  $("shuffle").disabled = !canPlay || tiles.length - pending.size < 2;
  $("exchange").disabled = !canPlay || game.bag_count < 7;
  $("exchange").setAttribute("aria-pressed", String(exchangeMode));
  $("confirm-exchange").hidden = !exchangeMode;
  $("confirm-exchange").disabled = !canPlay || !toExchange.size;
  for (const action of ["pass", "hint", "resign"]) $(action).disabled = !canPlay;
  $("hint").disabled ||= opponents.find(({id}) => id === "csc-fast")?.available === false;
  $("new-open").disabled = !!busy;
  $("recent-open").disabled = !!busy;
  $("play-again").disabled = !!busy;

  let text = "Select a tile, then choose a board square.";
  let previewState = "";
  if (busy) text = busy;
  else if (exchangeMode) {
    text = toExchange.size ? toExchange.size + " selected for exchange." : "Pick tiles to exchange.";
    if (actionHint) text = actionHint + " " + text;
  }
  else if (pending.size && !validation) text = "Checking placement…";
  else if (validation?.valid) {
    text = (actionHint ? actionHint + " " : "") + validation.words.join(", ") + " · " + validation.score + " pts";
    previewState = "valid";
  } else if (validation) {
    text = validation.error;
    previewState = "invalid";
  } else if (actionHint) text = actionHint;
  else if (game && game.status !== "active") text = "This game has ended.";
  $("preview").textContent = text;
  $("preview").dataset.state = previewState;
  $("rack-help").textContent = game ? "Click or drag to place a tile." : "Start a game to draw your tiles.";
}

function renderGame() {
  const active = game?.status === "active";
  $("turn-status").textContent = busy === "Engine thinking…" ? busy :
    (active ? "Turn " + game.turn + " · " + (game.current_player === "human" ? "Your turn" : "Engine") :
    (game ? "Game over" : "Ready to play"));
  $("human-player").classList.toggle("active", active && game.current_player === "human" && !busy);
  $("engine-player").classList.toggle("active", active && (game.current_player === "engine" || busy === "Engine thinking…"));
  $("human-score").textContent = game?.scores.human ?? "—";
  $("engine-score").textContent = game?.scores.engine ?? "—";
  $("opponent-name").textContent = game?.opponent_name || "Engine";
  $("bag-count").textContent = game?.bag_count ?? "—";
  $("scoreless-count").textContent = game?.scoreless_turns ?? "—";
  $("game-over").hidden = !game || active;
  if (game && !active) {
    $("result-title").textContent = game.winner === "human" ? "You won!" : (game.winner ? game.opponent_name + " won" : "It’s a tie");
    const reason = {resignation: "Resigned", played_out: "Played out", six_scoreless_turns: "Six scoreless turns"}[game.reason];
    $("result-summary").textContent = "Final score: " + game.scores.human + "–" + game.scores.engine + (reason ? " · " + reason : "");
  }
  const history = game?.history ?? [];
  $("history-count").textContent = history.length ? history.length + (history.length === 1 ? " turn" : " turns") : "";
  $("history-empty").hidden = history.length !== 0;
  $("history").replaceChildren(...history.slice().reverse().map((move) => {
    const entry = node("li");
    const description = node("div");
    const detail = move.type === "play" ? move.words.join(", ") :
      (move.type === "pass" ? "Pass" : "Exchanged " + move.exchange_count + (move.exchange_count === 1 ? " tile" : " tiles"));
    description.append(node("span", "history-player", move.player === "human" ? "You" : game.opponent_name),
      node("span", "history-move muted", detail));
    entry.append(node("small", "muted", "#" + move.turn), description, node("strong", "history-score", "+" + move.score));
    return entry;
  }));
  for (const [letter, {item, count}] of tracker) {
    const quantity = game?.unseen_tile_counts[letter];
    count.textContent = quantity ?? "–";
    item.classList.toggle("depleted", quantity === 0);
  }
  $("unseen-total").textContent = game ? game.bag_count + game.opponent_rack_count + " total" : "";
  renderDraft();
}

function renderDraft() {
  renderBoard();
  renderRack();
  renderControls();
}

function placements() {
  return Array.from(pending.values(), ({row, col, tile, assigned}) => ({row, col, tile, assigned}));
}

function checkDraft() {
  cancelValidation();
  if (!pending.size) return;
  const path = gamePath("validate");
  const data = {placements: placements()};
  validateTimer = setTimeout(async () => {
    const controller = new AbortController();
    validateRequest = controller;
    try {
      const result = await api(path, {data, signal: controller.signal});
      if (validateRequest === controller) validation = result;
    } catch (error) {
      if (!controller.signal.aborted) validation = {valid: false, error: error.message};
    } finally {
      if (validateRequest === controller) {
        validateRequest = null;
        renderControls();
      }
    }
  }, 140);
}

function draftChanged() {
  actionHint = "";
  for (const cell of pending.values()) cell.hinted = false;
  checkDraft();
  renderDraft();
}

function canDrop(index) {
  const row = Math.floor(index / 15), col = index % 15;
  return editable() && !exchangeMode && game.board[row]?.[col] === "." && !pending.has(index);
}

function focusCell(index, moveFocus = false) {
  cells[boardFocus].tabIndex = -1;
  cells[index].tabIndex = 0;
  boardFocus = index;
  if (moveFocus) cells[index].focus({preventScroll: true});
}

function placeTile(id, index, assigned) {
  if (!canDrop(index) || usedTiles().has(id)) return;
  const tile = tiles.find((item) => item.id === id);
  if (!tile) return;
  if (tile.letter === "?" && !assigned) {
    blankTarget = {id, index};
    $("blank-dialog").showModal();
    return;
  }
  pending.set(index, {id, row: Math.floor(index / 15), col: index % 15, tile: tile.letter, assigned});
  selected = null;
  draftChanged();
}

function pickTile(id) {
  if (!editable() || usedTiles().has(id)) return;
  if (exchangeMode) {
    if (toExchange.has(id)) toExchange.delete(id);
    else toExchange.add(id);
  } else {
    selected = selected === id ? null : id;
  }
  renderRack();
  renderControls();
}

function recall() {
  pending.clear();
  toExchange.clear();
  selected = null;
  draftChanged();
}

function setDropTarget(cell) {
  if (highlightedDrop === cell) return;
  highlightedDrop?.classList.remove("drag-target");
  highlightedDrop = cell;
  cell?.classList.add("drag-target");
}

function dropTile(cell, id) {
  if (!cell) return;
  const index = Number(cell.dataset.index);
  focusCell(index);
  placeTile(id, index);
}

function bindBoard() {
  board.addEventListener("click", (event) => {
    const cell = event.target.closest(".board-cell");
    if (!cell) return;
    const index = Number(cell.dataset.index);
    focusCell(index);
    if (!editable() || exchangeMode) return;
    if (pending.delete(index)) {
      draftChanged();
    } else if (selected !== null) {
      placeTile(selected, index);
    }
  });
  board.addEventListener("keydown", (event) => {
    const cell = event.target.closest(".board-cell");
    if (!cell) return;
    const index = Number(cell.dataset.index);
    const row = Math.floor(index / 15), col = index % 15;
    const offsets = {ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [-1, 0], ArrowDown: [1, 0]};
    if (!Object.hasOwn(offsets, event.key)) return;
    event.preventDefault();
    const [dr, dc] = offsets[event.key];
    const r = row + dr, c = col + dc;
    if (r >= 0 && r < 15 && c >= 0 && c < 15) focusCell(r * 15 + c, true);
  });
  board.addEventListener("dragover", (event) => {
    const cell = event.target.closest(".board-cell");
    if (!cell || dragged === null || !canDrop(Number(cell.dataset.index))) {
      setDropTarget(null);
      return;
    }
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    setDropTarget(cell);
  });
  board.addEventListener("dragleave", (event) => {
    if (!board.contains(event.relatedTarget)) setDropTarget(null);
  });
  board.addEventListener("drop", (event) => {
    if (dragged === null) return;
    event.preventDefault();
    setDropTarget(null);
    dropTile(event.target.closest(".board-cell"), dragged);
    dragged = null;
  });
}

function bindRack() {
  rack.addEventListener("click", (event) => {
    const tile = event.target.closest(".rack-tile");
    if (tile) pickTile(Number(tile.dataset.tileId));
  });
  rack.addEventListener("dragstart", (event) => {
    const tile = event.target.closest(".rack-tile");
    if (!tile || !editable() || exchangeMode || touchDrag) {
      event.preventDefault();
      return;
    }
    dragged = Number(tile.dataset.tileId);
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", String(dragged));
  });
  document.addEventListener("dragend", () => {
    dragged = null;
    setDropTarget(null);
  });
  rack.addEventListener("pointerdown", (event) => {
    const tile = event.target.closest(".rack-tile");
    if (event.pointerType !== "touch" || !event.isPrimary || !tile || !editable() || exchangeMode) return;
    touchDrag = {id: Number(tile.dataset.tileId), pointer: event.pointerId, x: event.clientX, y: event.clientY, tile};
  });
  rack.addEventListener("pointermove", (event) => {
    const drag = touchDrag;
    if (!drag || drag.pointer !== event.pointerId) return;
    if (!drag.ghost) {
      if (Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 8) return;
      drag.ghost = drag.tile.cloneNode(true);
      drag.ghost.classList.add("drag-ghost");
      drag.ghost.tabIndex = -1;
      drag.ghost.setAttribute("aria-hidden", "true");
      document.body.append(drag.ghost);
    }
    drag.ghost.style.left = event.clientX + "px";
    drag.ghost.style.top = event.clientY + "px";
    const cell = document.elementFromPoint(event.clientX, event.clientY)?.closest(".board-cell");
    setDropTarget(cell && canDrop(Number(cell.dataset.index)) ? cell : null);
  });
  function finishTouch(event) {
    const drag = touchDrag;
    if (!drag || drag.pointer !== event.pointerId) return;
    touchDrag = null;
    if (!drag.ghost) return;
    drag.ghost.remove();
    const cell = highlightedDrop;
    setDropTarget(null);
    if (event.type === "pointerup") dropTile(cell, drag.id);
  }
  rack.addEventListener("pointerup", finishTouch);
  rack.addEventListener("pointercancel", finishTouch);
}

async function perform(label, operation, onError = (error) => showNotice(error.message)) {
  if (busy) return;
  busy = label;
  showNotice();
  renderGame();
  try {
    await operation();
  } catch (error) {
    onError(error);
  } finally {
    busy = "";
    renderGame();
  }
}

function submitMove(data) {
  if (!editable()) return;
  return perform("Engine thinking…", async () => setGame(await api(gamePath("move"), {data})));
}

function showHint(hint) {
  const available = tiles.slice();
  function take(letter) {
    const index = available.findIndex((tile) => tile.letter === letter);
    if (index < 0) throw new Error("The hint doesn’t match your rack. Reload the game and try again.");
    return available.splice(index, 1)[0].id;
  }
  const hinted = hint.placements.map((cell) => ({...cell, id: take(cell.tile), hinted: true}));
  const exchange = hint.type === "exchange" ? Array.from(hint.tiles, take) : [];
  pending.clear();
  toExchange.clear();
  selected = null;
  exchangeMode = hint.type === "exchange";
  if (hint.type === "play") {
    for (const cell of hinted) pending.set(cell.row * 15 + cell.col, cell);
    actionHint = "Hint:";
  } else if (exchangeMode) {
    for (const id of exchange) toExchange.add(id);
    actionHint = "Hint:";
  } else {
    actionHint = "Hint: pass this turn.";
  }
  checkDraft();
}

async function setupGame(again = false) {
  const dialog = $("new-dialog");
  const select = $("opponent");
  const preferred = again ? game.opponent_id : select.value || game?.opponent_id || "csc-fast";
  if (again) $("new-form").elements.first.value = String(game.human_goes_first);
  $("new-status").textContent = "Loading opponents…";
  $("start").disabled = true;
  select.disabled = true;
  dialog.showModal();
  try {
    ({opponents} = await api("/api/opponents"));
    renderControls();
    select.replaceChildren(...opponents.map(({id, name, available}) => {
      const option = node("option", "", available ? name : name + " (unavailable)");
      option.value = id;
      option.disabled = !available;
      return option;
    }));
    const opponent = opponents.find(({id, available}) => id === preferred && available) ||
      opponents.find(({available}) => available);
    if (opponent) select.value = opponent.id;
    else select.selectedIndex = -1;
    $("new-status").textContent = opponent ? "" : "No opponents are available right now.";
    $("start").disabled = !opponent;
    select.disabled = !opponent;
  } catch (error) {
    $("new-status").textContent = error.message;
  }
}

async function showRecent() {
  const dialog = $("recent-dialog");
  const list = $("recent-list");
  const status = $("recent-status");
  list.replaceChildren();
  status.textContent = "Loading games…";
  dialog.showModal();
  try {
    const {games} = await api("/api/games");
    status.textContent = games.length ? "" : "Your games will appear here.";
    for (const entry of games) {
      const item = button("");
      const score = entry.scores.human + "–" + entry.scores.engine;
      item.append(node("span", "", entry.opponent_name), node("small", "", score + (entry.status === "active" ? " · In progress" : " · Ended")));
      item.addEventListener("click", async () => {
        await perform("Loading game…", async () => {
          setGame(await api("/api/games/" + entry.id));
          dialog.close();
        }, (error) => { status.textContent = error.message; });
      });
      const row = node("li");
      row.append(item);
      list.append(row);
    }
  } catch (error) {
    status.textContent = error.message;
  }
}

function bindControls() {
  $("new-open").addEventListener("click", () => setupGame());
  $("play-again").addEventListener("click", () => setupGame(true));
  $("recent-open").addEventListener("click", showRecent);
  $("new-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (busy || $("start").disabled) return;
    const first = event.currentTarget.elements.first.value;
    const data = {opponent_id: $("opponent").value, human_goes_first: first === "random" ? first : first === "true"};
    $("start").disabled = true;
    $("new-status").textContent = first === "true" ? "Setting up your game…" : "Waiting for the first turn…";
    perform(first === "true" ? "Starting game…" : "Engine thinking…", async () => {
      try {
        setGame(await api("/api/games", {data}));
        $("new-dialog").close();
      } finally {
        $("start").disabled = false;
      }
    }, (error) => { $("new-status").textContent = error.message; });
  });
  document.querySelectorAll("[data-close]").forEach((item) => {
    item.addEventListener("click", () => $(item.dataset.close).close());
  });
  for (const letter of LETTERS.slice(0, -1)) {
    const choice = button(letter);
    choice.addEventListener("click", () => {
      const target = blankTarget;
      $("blank-dialog").close();
      if (target) {
        placeTile(target.id, target.index, letter);
        focusCell(target.index, true);
      }
    });
    $("blank-letters").append(choice);
  }
  $("blank-dialog").addEventListener("close", () => { blankTarget = null; });
  $("play").addEventListener("click", () => {
    if (validation?.valid) submitMove({type: "play", placements: placements()});
  });
  $("recall").addEventListener("click", recall);
  $("shuffle").addEventListener("click", () => {
    const used = usedTiles();
    const free = tiles.flatMap((tile, index) => used.has(tile.id) ? [] : [index]);
    for (let i = free.length - 1; i > 0; i--) {
      const a = free[i], b = free[Math.floor(Math.random() * (i + 1))];
      [tiles[a], tiles[b]] = [tiles[b], tiles[a]];
    }
    renderRack();
  });
  $("exchange").addEventListener("click", () => {
    exchangeMode = !exchangeMode;
    recall();
  });
  $("confirm-exchange").addEventListener("click", () => {
    submitMove({type: "exchange", tiles: tiles.filter(({id}) => toExchange.has(id)).map(({letter}) => letter).join("")});
  });
  $("pass").addEventListener("click", () => submitMove({type: "pass"}));
  $("hint").addEventListener("click", () => {
    perform("Finding a hint…", async () => showHint((await api(gamePath("hint"), {method: "POST"})).hint));
  });
  $("resign").addEventListener("click", () => $("resign-dialog").showModal());
  $("confirm-resign").addEventListener("click", () => {
    $("resign-dialog").close();
    perform("Resigning…", async () => setGame(await api(gamePath("resign"), {method: "POST"})));
  });
}

initBoard();
initTracker();
bindBoard();
bindRack();
bindControls();
renderGame();

const previous = savedGameId();
if (previous && /^[0-9a-f]{32}$/.test(previous)) {
  perform("Loading game…", async () => setGame(await api("/api/games/" + previous)));
}
