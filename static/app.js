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
const OVERTIME_LIMIT = 10 * 60 * 1000;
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
let typingCursor = null;
const typedStack = [];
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
let setupRequest = null;
let ignoreTouchClick = 0;
const touchOnly = matchMedia("(hover: none) and (pointer: coarse)");
let clockSyncedAt = 0;
let engineStartedAt = null;
let nextForfeitCheck = 0;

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
  if (!response.ok || !payload || typeof payload !== "object" || Array.isArray(payload)) {
    throw Object.assign(new Error(typeof payload?.error === "string" ? payload.error : "CSC Play is unavailable. Try again."),
      {status: response.status, game: payload?.game});
  }
  return payload;
}

function requirePayload(valid) {
  if (!valid) throw new Error("CSC Play returned an invalid response. Try again.");
}

const strings = (value) => Array.isArray(value) && value.every((entry) => typeof entry === "string");
const validCell = (p) => p && Number.isInteger(p.row) && p.row >= 0 && p.row < 15 &&
  Number.isInteger(p.col) && p.col >= 0 && p.col < 15 && typeof p.tile === "string" &&
  /^[A-Z?]$/.test(p.tile) && (p.tile !== "?" || (typeof p.assigned === "string" && /^[A-Z]$/.test(p.assigned)));
const validCells = (value) => Array.isArray(value) && value.every(validCell);
const optionalString = (value) => value == null || typeof value === "string";
const validSummary = (g) => g && typeof g.id === "string" && /^[0-9a-f]{32}$/.test(g.id) &&
  typeof g.opponent_name === "string" && ["active", "finished", "resigned"].includes(g.status) &&
  Number.isInteger(g.scores?.human) && Number.isInteger(g.scores?.engine);
const validHistory = (row) => row && ["play", "pass", "exchange", "adjustment", "resign"].includes(row.type) &&
  strings(row.words) && validCells(row.placements) && Number.isInteger(row.score) && Number.isInteger(row.turn) &&
  optionalString(row.coordinate) && optionalString(row.tiles) && optionalString(row.reason) &&
  (row.type !== "exchange" || Number.isInteger(row.exchange_count));

const validClock = (clock) => clock == null || (Number.isInteger(clock.minutes) &&
  Number.isInteger(clock.remaining_ms?.human) && Number.isInteger(clock.remaining_ms?.engine));

function gamePath(action = "") {
  return "/api/games/" + game.id + (action ? "/" + action : "");
}

function savedGameId(id) {
  try {
    if (id === null) localStorage.removeItem(ID_KEY);
    else if (id !== undefined) localStorage.setItem(ID_KEY, id);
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

function setGame(state, resetFocus = false) {
  requirePayload(validSummary(state) && typeof state.opponent_id === "string" && optionalString(state.reason) &&
    typeof state.human_goes_first === "boolean" && strings(state.board) && state.board.length === 15 &&
    state.board.every((row) => /^[.A-Za-z]{15}$/.test(row)) &&
    typeof state.human_rack === "string" && /^[A-Z?]{0,7}$/.test(state.human_rack) &&
    Number.isInteger(state.bag_count) && Number.isInteger(state.opponent_rack_count) && Number.isInteger(state.scoreless_turns) &&
    state.unseen_tile_counts && [...LETTERS].every((tile) => Number.isInteger(state.unseen_tile_counts[tile])) &&
    (state.status !== "active" || (Number.isInteger(state.turn) && ["human", "engine"].includes(state.current_player))) &&
    Array.isArray(state.history) && state.history.every(validHistory) && validCells(state.last_move) && validClock(state.clock));
  game = state;
  clockSyncedAt = Date.now();
  if (resetFocus) focusCell(112);
  tiles = Array.from(game.human_rack, (letter, id) => ({letter, id}));
  pending.clear();
  toExchange.clear();
  selected = null;
  clearTyping();
  exchangeMode = false;
  actionHint = "";
  cancelValidation();
  savedGameId(state.id);
  renderGame();
}

function renderBoard() {
  const fresh = new Set(game?.last_move.map(({row, col}) => row * 15 + col));
  for (const [index, cell] of cells.entries()) {
    const row = Math.floor(index / 15), col = index % 15;
    const square = COLS[col] + (row + 1);
    const premium = PREMIUM[PREMIUMS[row][col]];
    const center = row === 7 && col === 7;
    const draft = exchangeMode ? null : pending.get(index);
    const played = game?.board[row][col] || ".";
    const isCursor = !exchangeMode && editable() && typingCursor?.index === index;
    cell.className = "board-cell";
    cell.draggable = Boolean(draft && editable());
    cell.setAttribute("aria-disabled", String(!editable() || exchangeMode || played !== "."));
    if (draft || played !== ".") {
      delete cell.dataset.dir;
      const blank = draft ? draft.tile === "?" : played !== played.toUpperCase();
      const letter = draft ? draft.assigned || draft.tile : played.toUpperCase();
      cell.classList.add("tile");
      if (blank) cell.classList.add("blank");
      if (draft) cell.classList.add(draft.hinted ? "hinted" : "pending");
      if (fresh.has(index) && !draft) cell.classList.add("fresh", game.last_move_player === "human" ? "human-fresh" : "engine-fresh");
      const state = draft ? (draft.hinted ? "Hint: " : "Pending: ") :
        (fresh.has(index) ? (game.last_move_player === "human" ? "You played: " : "Engine played: ") : "");
      renderTile(cell, letter, blank);
      cell.setAttribute("aria-label", square + ", " + state + (blank ? "blank as " : "") + letter);
    } else {
      if (premium) cell.classList.add("premium-" + premium[0]);
      if (center) cell.classList.add("center");
      if (isCursor) {
        cell.classList.add("typing-cursor", typingCursor.dir === "V" ? "typing-v" : "typing-h");
        cell.dataset.dir = typingCursor.dir;
        cell.replaceChildren(node("span", "cursor-arrow", typingCursor.dir === "V" ? "↓" : "→"));
        const dirLabel = typingCursor.dir === "V" ? "typing vertically" : "typing horizontally";
        cell.setAttribute("aria-label", square + (center ? ", center, double word" : (premium ? ", " + premium[1] : "")) + ", " + dirLabel);
      } else {
        delete cell.dataset.dir;
        cell.textContent = center ? "★" : (premium?.[0].toUpperCase() || "");
        cell.setAttribute("aria-label", square + (center ? ", center, double word" : (premium ? ", " + premium[1] : "")));
      }
    }
  }
}

function usedTiles() {
  return new Set(Array.from(pending.values(), ({id}) => id));
}

function renderRack() {
  const content = document.createDocumentFragment();
  const focused = document.activeElement?.dataset.tileId;
  const used = exchangeMode ? new Set() : usedTiles();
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
  $("play").textContent = validation?.retry && !exchangeMode ? "Retry check" : "Play" + score;
  $("play").disabled = !canPlay || exchangeMode || !(validation?.valid || validation?.retry);
  $("play").hidden = exchangeMode;
  $("recall").disabled = !canPlay || !(exchangeMode ? toExchange.size : pending.size);
  $("shuffle").disabled = !canPlay || (exchangeMode ? tiles.length : tiles.length - pending.size) < 2;
  $("exchange").disabled = !canPlay || game.bag_count < 7;
  $("exchange").title = game && game.bag_count < 7 ? "Exchange requires at least 7 tiles in the bag" : "";
  $("exchange").setAttribute("aria-pressed", String(exchangeMode));
  $("confirm-exchange").hidden = !exchangeMode;
  $("confirm-exchange").disabled = !canPlay || !toExchange.size;
  for (const action of ["pass", "hint", "resign"]) $(action).disabled = !canPlay;
  $("hint").disabled ||= opponents.find(({id}) => id === "csc-fast")?.available === false;
  $("new-open").disabled = !!busy;
  $("recent-open").disabled = !!busy;
  $("play-again").disabled = !!busy;

  let text = touchOnly.matches ? "Tap a tile, then tap a square." : "Select a tile or click a board square to type.";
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
  else if (typingCursor && !touchOnly.matches) {
    text = typingCursor.dir === "V"
      ? "Typing vertically — click square again for horizontal."
      : "Typing horizontally — click square again for vertical.";
  }
  $("preview").textContent = text;
  if (!busy && !exchangeMode && validation?.valid && validation.bingo) {
    $("preview").append(" ", node("span", "bingo", "+50 bingo"));
  }
  $("preview").dataset.state = previewState;
  $("rack-help").textContent = !game ? "Start a game to draw your tiles." :
    game.status !== "active" ? "Game over." : exchangeMode ? "Select rack tiles to exchange." :
    touchOnly.matches ? "Tap or drag tiles to the board." : "Click, drag, or click a square to type.";
}

function remainingTime() {
  const {human, engine} = game.clock.remaining_ms;
  if (game.status !== "active") return {human, engine};
  const now = Date.now();
  const humanElapsed = Math.max(0, (engineStartedAt ?? now) - clockSyncedAt);
  const engineElapsed = engineStartedAt === null ? 0 : Math.max(0, now - engineStartedAt);
  return {human: human - humanElapsed, engine: engine - engineElapsed};
}

function formatClock(ms) {
  const seconds = ms > 0 ? Math.ceil(ms / 1000) : Math.floor(-ms / 1000);
  return (ms < 0 && seconds ? "−" : "") + Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}

function renderClocks() {
  const remaining = game?.clock ? remainingTime() : null;
  for (const player of ["human", "engine"]) {
    const clock = $(player + "-clock");
    clock.hidden = !remaining;
    if (!remaining) continue;
    clock.textContent = formatClock(remaining[player]);
    clock.classList.toggle("low", remaining[player] <= 60000);
  }
  let status = "";
  if (remaining && game.status === "active") {
    const overtime = Math.floor(-remaining.human / 1000);
    if (overtime > 0) status = "Overtime: −" + Math.ceil(overtime / 60) * 10 + " points at the end of the game.";
    else if (remaining.human <= 60000) status = "Less than a minute left.";
  }
  if ($("clock-status").textContent !== status) $("clock-status").textContent = status;
  return remaining;
}

function tickClock() {
  const remaining = renderClocks();
  if (!remaining || game.status !== "active" || busy || remaining.human > -OVERTIME_LIMIT || Date.now() < nextForfeitCheck) return;
  nextForfeitCheck = Date.now() + 5000;
  perform("Time is up…", async () => setGame(await api(gamePath())));
}

function renderGame() {
  renderClocks();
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
    const reason = {resignation: "Resigned", played_out: "Played out", six_scoreless_turns: "Six scoreless turns", time_forfeit: "Lost on time"}[game.reason];
    $("result-summary").textContent = "Final score: " + game.scores.human + "–" + game.scores.engine + (reason ? " · " + reason : "");
  }
  const history = game?.history ?? [];
  const turns = history.filter(({type}) => type !== "adjustment").length;
  $("history-count").textContent = turns ? turns + (turns === 1 ? " turn" : " turns") : "";
  $("history-empty").hidden = history.length !== 0;
  $("history").replaceChildren(...history.slice().reverse().map((move) => {
    const entry = node("li");
    const description = node("div");
    const blanks = move.placements.filter(({tile}) => tile === "?").map(({assigned}) => assigned);
    const detail = {
      play: [move.coordinate, move.words.join(", "), blanks.length ? "Blank: " + blanks.join(", ") : ""].filter(Boolean).join(" · "),
      pass: "Pass", exchange: "Exchanged " + (move.tiles || move.exchange_count + (move.exchange_count === 1 ? " tile" : " tiles")),
      adjustment: {played_out: "Play-out rack adjustment", overtime: "Overtime penalty", time_forfeit: "Time forfeit adjustment"}[move.reason] ||
        "Six scoreless turns · rack deduction",
      resign: "Resigned",
    }[move.type];
    const detailNode = node("span", "history-move muted", detail);
    if (move.bingo) detailNode.append(" ", node("span", "bingo", "+50 bingo"));
    description.append(node("span", "history-player", move.player === "human" ? "You" : game.opponent_name),
      detailNode);
    entry.append(node("small", "muted", "#" + move.turn), description,
      node("strong", "history-score", (move.score >= 0 ? "+" : "−") + Math.abs(move.score)));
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
      requirePayload(typeof result.valid === "boolean" && Number.isInteger(result.score) && strings(result.words) &&
        (result.valid || typeof result.error === "string"));
      if (validateRequest === controller) validation = result;
    } catch (error) {
      if (!controller.signal.aborted) validation = {valid: false, error: error.message, retry: true};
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

function clearTyping() {
  typingCursor = null;
  typedStack.length = 0;
}

function nextEmptyIndex(index, dir, step = 1) {
  const dr = dir === "V" ? step : 0;
  const dc = dir === "H" ? step : 0;
  let row = Math.floor(index / 15) + dr;
  let col = (index % 15) + dc;
  while (row >= 0 && row < 15 && col >= 0 && col < 15) {
    const candidate = row * 15 + col;
    if (game.board[row][col] === "." && !pending.has(candidate)) return candidate;
    row += dr;
    col += dc;
  }
  return null;
}

function advanceTypingCursor(fromIndex) {
  if (!typingCursor) return;
  const next = nextEmptyIndex(fromIndex, typingCursor.dir, 1);
  typingCursor = {index: next, dir: typingCursor.dir};
  if (next !== null) focusCell(next, true);
}

function findAvailableTile(letter) {
  const used = usedTiles();
  const natural = tiles.find((tile) => !used.has(tile.id) && tile.letter === letter);
  if (natural) return {tile: natural, assigned: undefined};
  const blank = tiles.find((tile) => !used.has(tile.id) && tile.letter === "?");
  if (blank) return {tile: blank, assigned: letter};
  return null;
}

function typeLetter(letter) {
  if (!typingCursor || typingCursor.index === null || !canDrop(typingCursor.index)) return;
  const match = findAvailableTile(letter);
  if (!match) return;
  const index = typingCursor.index;
  pending.set(index, {
    id: match.tile.id,
    row: Math.floor(index / 15),
    col: index % 15,
    tile: match.tile.letter,
    assigned: match.assigned,
  });
  selected = null;
  typedStack.push(index);
  advanceTypingCursor(index);
  draftChanged();
}

function backspaceTyping() {
  if (!typingCursor) return;
  while (typedStack.length) {
    const prev = typedStack.pop();
    if (pending.delete(prev)) {
      typingCursor = {index: prev, dir: typingCursor.dir};
      focusCell(prev, true);
      draftChanged();
      return;
    }
  }
  if (typingCursor.index === null) return;
  const dr = typingCursor.dir === "V" ? -1 : 0;
  const dc = typingCursor.dir === "H" ? -1 : 0;
  let row = Math.floor(typingCursor.index / 15) + dr;
  let col = (typingCursor.index % 15) + dc;
  while (row >= 0 && row < 15 && col >= 0 && col < 15) {
    const candidate = row * 15 + col;
    if (pending.delete(candidate)) {
      typingCursor = {index: candidate, dir: typingCursor.dir};
      focusCell(candidate, true);
      draftChanged();
      return;
    }
    if (game.board[row][col] === ".") {
      typingCursor = {index: candidate, dir: typingCursor.dir};
      focusCell(candidate, true);
      renderDraft();
      return;
    }
    row += dr;
    col += dc;
  }
}

function placeTile(id, index, assigned, {advanceTyping = false} = {}) {
  if (!canDrop(index) || usedTiles().has(id)) return;
  const tile = tiles.find((item) => item.id === id);
  if (!tile) return;
  if (tile.letter === "?" && !assigned) {
    blankTarget = {id, index, fromTyping: advanceTyping};
    $("blank-dialog").showModal();
    return;
  }
  pending.set(index, {id, row: Math.floor(index / 15), col: index % 15, tile: tile.letter, assigned});
  selected = null;
  if (advanceTyping && typingCursor) {
    typedStack.push(index);
    advanceTypingCursor(index);
  } else {
    clearTyping();
  }
  draftChanged();
}

function pickTile(id) {
  if (!editable() || (!exchangeMode && usedTiles().has(id))) return;
  clearTyping();
  if (exchangeMode) {
    if (toExchange.has(id)) toExchange.delete(id);
    else toExchange.add(id);
  } else {
    selected = selected === id ? null : id;
  }
  renderDraft();
}

function recall() {
  if (!exchangeMode) pending.clear();
  toExchange.clear();
  selected = null;
  clearTyping();
  draftChanged();
}

function setDropTarget(cell) {
  if (highlightedDrop === cell) return;
  highlightedDrop?.classList.remove("drag-target");
  highlightedDrop = cell;
  cell?.classList.add("drag-target");
}

function dropTile(cell, source) {
  if (!cell) return;
  const index = Number(cell.dataset.index);
  if (!canDrop(index)) return;
  focusCell(index);
  if (source.index === undefined) {
    placeTile(source.id, index);
  } else {
    const draft = pending.get(source.index);
    if (!draft) return;
    pending.delete(source.index);
    pending.set(index, {...draft, row: Math.floor(index / 15), col: index % 15});
    selected = null;
    clearTyping();
    draftChanged();
  }
}

function dragSource(target) {
  if (!(target instanceof Element)) return;
  const onRack = target.closest(".rack-tile[data-tile-id]");
  if (onRack) return {id: Number(onRack.dataset.tileId), tile: onRack};
  const onBoard = target.closest(".board-cell[data-index]");
  const index = Number(onBoard?.dataset.index);
  if (pending.has(index)) return {index, tile: onBoard};
}

function bindBoard() {
  board.addEventListener("click", (event) => {
    const cell = event.target.closest(".board-cell");
    if (!cell) return;
    if (event.detail && performance.now() < ignoreTouchClick) return;
    const index = Number(cell.dataset.index);
    focusCell(index);
    if (!editable() || exchangeMode) return;
    if (pending.get(index)?.tile === "?") {
      clearTyping();
      blankTarget = {index, edit: true};
      $("remove-blank").hidden = false;
      $("blank-dialog").showModal();
      renderDraft();
    } else if (pending.delete(index)) {
      clearTyping();
      draftChanged();
    } else if (selected !== null) {
      placeTile(selected, index);
    } else if (canDrop(index)) {
      if (typingCursor?.index === index) {
        typingCursor = {index, dir: typingCursor.dir === "H" ? "V" : "H"};
      } else {
        typingCursor = {index, dir: "H"};
        typedStack.length = 0;
      }
      renderDraft();
    } else if (typingCursor) {
      clearTyping();
      renderDraft();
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
    if (r >= 0 && r < 15 && c >= 0 && c < 15) {
      const next = r * 15 + c;
      focusCell(next, true);
      if (typingCursor) {
        if (canDrop(next)) typingCursor = {index: next, dir: typingCursor.dir};
        else clearTyping();
        renderDraft();
      }
    }
  });
  document.addEventListener("keydown", (event) => {
    if (!typingCursor || !editable() || exchangeMode) return;
    if (document.querySelector("dialog[open]")) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const tag = event.target?.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    const onBoardOrBody = board.contains(event.target) || event.target === document.body;
    if (/^[a-zA-Z]$/.test(event.key)) {
      event.preventDefault();
      typeLetter(event.key.toUpperCase());
    } else if (event.key === "?") {
      if (typingCursor.index === null || !canDrop(typingCursor.index)) return;
      const used = usedTiles();
      const blank = tiles.find((tile) => !used.has(tile.id) && tile.letter === "?");
      if (!blank) return;
      event.preventDefault();
      placeTile(blank.id, typingCursor.index, undefined, {advanceTyping: true});
    } else if (event.key === "Backspace") {
      event.preventDefault();
      backspaceTyping();
    } else if (event.key === "Escape") {
      event.preventDefault();
      clearTyping();
      renderDraft();
    } else if (event.key === " " && onBoardOrBody && typingCursor.index !== null) {
      event.preventDefault();
      typingCursor = {index: typingCursor.index, dir: typingCursor.dir === "H" ? "V" : "H"};
      renderDraft();
    } else if (event.key === "Enter" && onBoardOrBody) {
      event.preventDefault();
      if (validation?.valid) submitMove({type: "play", placements: placements()});
    }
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
    if (event.detail && performance.now() < ignoreTouchClick) return;
    const tile = event.target.closest(".rack-tile");
    if (tile) pickTile(Number(tile.dataset.tileId));
  });
  document.addEventListener("dragstart", (event) => {
    const source = dragSource(event.target);
    if (!source || !editable() || exchangeMode || touchDrag) {
      event.preventDefault();
      return;
    }
    dragged = source;
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", String(source.id ?? source.index));
  });
  document.addEventListener("dragend", () => {
    dragged = null;
    setDropTarget(null);
  });
  document.addEventListener("pointerdown", (event) => {
    if (event.pointerType !== "touch" || !event.isPrimary || !editable() || exchangeMode) return;
    const source = dragSource(event.target);
    if (!source) return;
    touchDrag = {...source, pointer: event.pointerId, x: event.clientX, y: event.clientY};
  });
  document.addEventListener("pointermove", (event) => {
    const drag = touchDrag;
    if (!drag || drag.pointer !== event.pointerId) return;
    if (!drag.ghost) {
      if (Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 8) return;
      drag.ghost = drag.tile.cloneNode(true);
      drag.ghost.className = "rack-tile drag-ghost";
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
    ignoreTouchClick = performance.now() + 120;
    drag.ghost.remove();
    const cell = highlightedDrop;
    setDropTarget(null);
    if (event.type === "pointerup") dropTile(cell, drag);
  }
  document.addEventListener("pointerup", finishTouch);
  document.addEventListener("pointercancel", finishTouch);
}

async function perform(label, operation, onError = (error) => showNotice(error.message)) {
  if (busy) return;
  busy = label;
  showNotice();
  try {
    renderGame();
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
  return submitTurn("move", "Engine thinking…", data);
}

function describeMove(move) {
  const actor = move.player === "human" ? "You" : (game?.opponent_name || "Engine");
  if (move.type === "play") {
    const words = move.words.join(", ");
    const at = move.coordinate ? " (" + move.coordinate + ")" : "";
    return actor + " played " + words + at + " for " + move.score + " pts.";
  }
  if (move.type === "exchange") {
    const count = move.exchange_count;
    return actor + " exchanged " + count + (count === 1 ? " tile." : " tiles.");
  }
  if (move.type === "pass") return actor + " passed.";
  return "";
}

function summarizeTurn(moves) {
  if (!Array.isArray(moves) || !moves.length) return "";
  const parts = [];
  const [first, second] = moves;
  if (first && (first.type === "exchange" || first.type === "pass")) parts.push(describeMove(first));
  if (second) parts.push(describeMove(second));
  else if (first && !parts.length) parts.push(describeMove(first));
  return parts.filter(Boolean).join(" ");
}

function submitTurn(action, label, data = {}) {
  return perform(label, async () => {
    if (action === "move") engineStartedAt = Date.now();
    try {
      const response = await api(gamePath(action), {data: {...data, expected_turn: game.turn}});
      setGame(response);
      if (action === "move") {
        actionHint = summarizeTurn(response.moves);
        renderControls();
      }
    } catch (error) {
      if (error.status !== 409 || error.game?.id !== game.id) {
        await syncClock();
        throw error;
      }
      setGame(error.game);
      showNotice(error.message);
    } finally {
      engineStartedAt = null;
    }
  });
}

async function syncClock() {
  if (!game.clock) return;
  const latest = await api(gamePath()).catch(() => null);
  if (!latest?.clock || latest.turn !== game.turn || !validClock(latest.clock)) return;
  game.clock = latest.clock;
  clockSyncedAt = Date.now();
}

function showHint(hint) {
  requirePayload(hint && ["play", "exchange", "pass"].includes(hint.type) && validCells(hint.placements) &&
    (hint.type !== "play" || hint.placements.length > 0) &&
    (hint.type !== "exchange" || (typeof hint.tiles === "string" && /^[A-Z?]{1,7}$/.test(hint.tiles))));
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
  clearTyping();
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
  if (again) {
    $("new-form").elements.first.value = String(game.human_goes_first);
    $("new-form").elements.minutes.value = String(game.clock?.minutes ?? 25);
  }
  $("new-status").textContent = "Loading opponents…";
  $("start").disabled = true;
  select.disabled = true;
  setupRequest?.abort();
  const controller = new AbortController();
  setupRequest = controller;
  dialog.showModal();
  try {
    const payload = await api("/api/opponents", {signal: controller.signal});
    if (!dialog.open || setupRequest !== controller || controller.signal.aborted) return;
    requirePayload(Array.isArray(payload.opponents) && payload.opponents.every((entry) => entry &&
      typeof entry.name === "string" && typeof entry.id === "string" && typeof entry.available === "boolean"));
    opponents = payload.opponents;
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
    $("new-status").textContent = opponent ? "" :
      (typeof payload.dictionary_error === "string" ? payload.dictionary_error : "No opponents are available right now.");
    $("start").disabled = !opponent;
    select.disabled = !opponent;
  } catch (error) {
    if (!controller.signal.aborted && dialog.open) $("new-status").textContent = error.message;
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
    requirePayload(Array.isArray(games) && games.every(validSummary));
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
    const dialog = $("new-dialog");
    const controller = setupRequest;
    const data = {opponent_id: $("opponent").value, human_goes_first: first === "random" ? first : first === "true",
      time_limit_minutes: Number(event.currentTarget.elements.minutes.value)};
    $("start").disabled = true;
    $("new-status").textContent = first === "false" ? "Waiting for the engine to open…" : "Setting up your game…";
    perform(first === "false" ? "Engine thinking…" : "Starting game…", async () => {
      try {
        const state = await api("/api/games", {data, signal: controller.signal});
        if (!dialog.open || controller.signal.aborted || setupRequest !== controller) return;
        setGame(state, true);
        if (!state.human_goes_first && state.history.length) {
          actionHint = describeMove(state.history[0]);
          renderControls();
        }
        dialog.close();
      } finally {
        if (dialog.open && setupRequest === controller) $("start").disabled = false;
      }
    }, (error) => {
      if (!controller.signal.aborted && dialog.open && setupRequest === controller) $("new-status").textContent = error.message;
    });
  });
  $("new-dialog").addEventListener("close", () => {
    if (!$("new-dialog").open) setupRequest?.abort();
  });
  document.querySelectorAll("[data-close]").forEach((item) => {
    item.addEventListener("click", () => $(item.dataset.close).close());
  });
  for (const letter of LETTERS.slice(0, -1)) {
    const choice = button(letter);
    choice.addEventListener("click", () => {
      const target = blankTarget;
      $("blank-dialog").close();
      if (target?.edit && pending.has(target.index)) {
        pending.get(target.index).assigned = letter;
        draftChanged();
        focusCell(target.index, true);
      } else if (target) {
        placeTile(target.id, target.index, letter, {advanceTyping: Boolean(target.fromTyping)});
        if (!target.fromTyping) focusCell(target.index, true);
      }
    });
    $("blank-letters").append(choice);
  }
  $("remove-blank").addEventListener("click", () => {
    if (blankTarget?.edit) pending.delete(blankTarget.index);
    $("blank-dialog").close();
    draftChanged();
  });
  $("blank-dialog").addEventListener("close", () => {
    blankTarget = null;
    $("remove-blank").hidden = true;
  });
  $("play").addEventListener("click", () => {
    if (validation?.retry) {
      checkDraft();
      renderControls();
    } else if (validation?.valid) submitMove({type: "play", placements: placements()});
  });
  $("recall").addEventListener("click", recall);
  $("shuffle").addEventListener("click", () => {
    const used = exchangeMode ? new Set() : usedTiles();
    const free = tiles.flatMap((tile, index) => used.has(tile.id) ? [] : [index]);
    for (let i = free.length - 1; i > 0; i--) {
      const a = free[i], b = free[Math.floor(Math.random() * (i + 1))];
      [tiles[a], tiles[b]] = [tiles[b], tiles[a]];
    }
    renderRack();
  });
  $("exchange").addEventListener("click", () => {
    exchangeMode = !exchangeMode;
    toExchange.clear();
    selected = null;
    clearTyping();
    actionHint = "";
    if (exchangeMode) cancelValidation();
    else checkDraft();
    renderDraft();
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
    submitTurn("resign", "Resigning…");
  });
}

initBoard();
initTracker();
bindBoard();
bindRack();
bindControls();
renderGame();
setInterval(tickClock, 250);

const previous = savedGameId();
if (previous && /^[0-9a-f]{32}$/.test(previous)) {
  perform("Loading game…", async () => setGame(await api("/api/games/" + previous)), (error) => {
    if (error.status === 404) savedGameId(null);
    else showNotice(error.message);
  });
}
