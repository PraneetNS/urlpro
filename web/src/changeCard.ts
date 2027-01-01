export interface ChangeCardInput {
  code: string;
  targetUrl: string;
  kindLabel: string;
  beforeText: string | null;
  afterText: string | null;
  fromTimestamp: string;
  toTimestamp: string;
}

const INK = "#14213D";
const PAPER = "#F5F0E6";
const INK_MUTED = "#4E576B";
const INK_FAINT = "#DCD7CE";
const PAPER_TINT = "#EAE4D8";

function wrapLines(ctx: CanvasRenderingContext2D, text: string, maxWidth: number, maxLines: number): string[] {
  const words = text.split(/\s+/);
  const lines: string[] = [];
  let current = "";

  for (const word of words) {
    const candidate = current ? `${current} ${word}` : word;
    if (ctx.measureText(candidate).width <= maxWidth) {
      current = candidate;
    } else {
      if (current) {
        lines.push(current);
      }
      current = word;
      if (lines.length >= maxLines) {
        break;
      }
    }
  }
  if (current && lines.length < maxLines) {
    lines.push(current);
  }
  if (lines.length === maxLines && words.length > 0) {
    const last = lines[maxLines - 1];
    if (last.length > 3 && !text.endsWith(last)) {
      lines[maxLines - 1] = `${last.slice(0, -1)}…`;
    }
  }
  return lines;
}

export function renderChangeCardDataUrl(input: ChangeCardInput): string | null {
  const canvas = document.createElement("canvas");
  canvas.width = 720;
  canvas.height = 540;
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    return null;
  }

  // Backdrop (paper tint)
  ctx.fillStyle = PAPER_TINT;
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  // Thermal receipt card body with torn sawtooth bottom edge
  const left = 28;
  const top = 24;
  const width = 664;
  const bodyBottom = 496;
  ctx.fillStyle = PAPER;
  ctx.beginPath();
  ctx.moveTo(left, top);
  ctx.lineTo(left + width, top);
  ctx.lineTo(left + width, bodyBottom);
  const tooth = 16;
  for (let x = left + width; x > left; x -= tooth) {
    const mid = Math.max(left, x - tooth / 2);
    const next = Math.max(left, x - tooth);
    ctx.lineTo(mid, bodyBottom + 10);
    ctx.lineTo(next, bodyBottom);
  }
  ctx.closePath();
  ctx.fill();
  ctx.strokeStyle = INK;
  ctx.lineWidth = 1.5;
  ctx.stroke();

  // Header
  ctx.fillStyle = INK;
  ctx.font = "bold 20px ui-monospace, Menlo, Consolas, monospace";
  ctx.fillText("SHORTTRACE · WHAT WE SAW", 52, 64);

  // Stamp badge
  const stamp = input.kindLabel.toUpperCase();
  ctx.font = "bold 13px ui-monospace, Menlo, Consolas, monospace";
  const stampWidth = ctx.measureText(stamp).width + 18;
  ctx.fillStyle = INK;
  ctx.fillRect(52, 78, stampWidth, 24);
  ctx.fillStyle = PAPER;
  ctx.fillText(stamp, 61, 95);

  let hostLabel = input.targetUrl;
  try {
    hostLabel = new URL(input.targetUrl).host;
  } catch {
    // Keep raw label if URL parsing fails
  }
  ctx.fillStyle = INK_MUTED;
  ctx.font = "13px ui-monospace, Menlo, Consolas, monospace";
  ctx.fillText(`/${input.code}+  ·  ${hostLabel}`, 52, 122);

  // Dashed divider
  ctx.strokeStyle = INK_MUTED;
  ctx.setLineDash([5, 4]);
  ctx.beginPath();
  ctx.moveTo(52, 134);
  ctx.lineTo(668, 134);
  ctx.stroke();
  ctx.setLineDash([]);

  // Before box (struck-through old value)
  ctx.fillStyle = PAPER_TINT;
  ctx.fillRect(52, 148, 616, 140);
  ctx.fillStyle = INK_MUTED;
  ctx.fillRect(52, 148, 4, 140);
  ctx.font = "bold 12px ui-monospace, Menlo, Consolas, monospace";
  ctx.fillText(`WE SAW ON ${input.fromTimestamp.toUpperCase()}`, 68, 170);

  ctx.fillStyle = INK;
  ctx.font = "15px ui-monospace, Menlo, Consolas, monospace";
  const beforeLines = wrapLines(ctx, input.beforeText ?? "(not present)", 584, 4);
  beforeLines.forEach((line, idx) => {
    const y = 198 + idx * 24;
    ctx.fillText(line, 68, y);
    if (input.beforeText) {
      const w = ctx.measureText(line).width;
      ctx.strokeStyle = INK;
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.moveTo(68, y - 5);
      ctx.lineTo(68 + w, y - 5);
      ctx.stroke();
    }
  });

  // After box (current value)
  ctx.fillStyle = INK_FAINT;
  ctx.fillRect(52, 302, 616, 140);
  ctx.fillStyle = INK;
  ctx.fillRect(52, 302, 4, 140);
  ctx.font = "bold 12px ui-monospace, Menlo, Consolas, monospace";
  ctx.fillText(`WE SAW ON ${input.toTimestamp.toUpperCase()}`, 68, 324);

  ctx.font = "bold 15px ui-monospace, Menlo, Consolas, monospace";
  const afterLines = wrapLines(ctx, input.afterText ?? "(removed from page)", 584, 4);
  afterLines.forEach((line, idx) => {
    ctx.fillText(line, 68, 352 + idx * 24);
  });

  // Footer promise limit
  ctx.fillStyle = INK_MUTED;
  ctx.font = "11px ui-monospace, Menlo, Consolas, monospace";
  ctx.fillText(
    "Snapshots record what our server saw at the times shown. Pages can differ by place or device.",
    52,
    474,
  );

  return canvas.toDataURL("image/png");
}

export function downloadChangeCard(input: ChangeCardInput, changeId: number): boolean {
  const dataUrl = renderChangeCardDataUrl(input);
  if (!dataUrl) {
    return false;
  }
  const link = document.createElement("a");
  link.href = dataUrl;
  link.download = `shorttrace-${input.code}-change-${changeId}.png`;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  return true;
}
