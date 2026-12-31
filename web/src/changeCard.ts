export interface ChangeCardInput {
  code: string;
  targetUrl: string;
  kindLabel: string;
  beforeText: string | null;
  afterText: string | null;
  fromTimestamp: string;
  toTimestamp: string;
}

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
  canvas.height = 520;
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    return null;
  }

  // Background
  ctx.fillStyle = "#f8fafc";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  // Outer card
  ctx.fillStyle = "#ffffff";
  ctx.strokeStyle = "#cbd5e1";
  ctx.lineWidth = 2;
  ctx.fillRect(24, 24, 672, 472);
  ctx.strokeRect(24, 24, 672, 472);

  // Header
  ctx.fillStyle = "#0f172a";
  ctx.font = "bold 22px system-ui, sans-serif";
  ctx.fillText("ShortTrace · What we saw", 48, 66);

  ctx.fillStyle = "#92400e";
  ctx.font = "bold 14px system-ui, sans-serif";
  ctx.fillText(input.kindLabel.toUpperCase(), 48, 92);

  let hostLabel = input.targetUrl;
  try {
    hostLabel = new URL(input.targetUrl).host;
  } catch {
    // Keep raw label if URL parsing fails
  }
  ctx.fillStyle = "#475569";
  ctx.font = "14px system-ui, sans-serif";
  ctx.fillText(`/${input.code}+  ·  ${hostLabel}`, 48, 116);

  // Before box
  ctx.fillStyle = "#fef2f2";
  ctx.fillRect(48, 136, 624, 140);
  ctx.fillStyle = "#991b1b";
  ctx.font = "bold 13px system-ui, sans-serif";
  ctx.fillText(`We saw on ${input.fromTimestamp}`, 64, 160);

  ctx.fillStyle = "#0f172a";
  ctx.font = "16px system-ui, sans-serif";
  const beforeLines = wrapLines(ctx, input.beforeText ?? "(not present)", 592, 4);
  beforeLines.forEach((line, idx) => {
    ctx.fillText(line, 64, 188 + idx * 24);
  });

  // After box
  ctx.fillStyle = "#f0fdf4";
  ctx.fillRect(48, 292, 624, 140);
  ctx.fillStyle = "#166534";
  ctx.font = "bold 13px system-ui, sans-serif";
  ctx.fillText(`We saw on ${input.toTimestamp}`, 64, 316);

  ctx.fillStyle = "#0f172a";
  ctx.font = "16px system-ui, sans-serif";
  const afterLines = wrapLines(ctx, input.afterText ?? "(removed from page)", 592, 4);
  afterLines.forEach((line, idx) => {
    ctx.fillText(line, 64, 344 + idx * 24);
  });

  // Footer promise limit
  ctx.fillStyle = "#64748b";
  ctx.font = "12px system-ui, sans-serif";
  ctx.fillText(
    "Snapshots record what our server saw at the times shown. Pages can differ by place or device.",
    48,
    468,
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
