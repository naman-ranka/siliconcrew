"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Layout as LayoutIcon, Loader2, CheckCircle2, Download, Maximize2, ZoomIn, ZoomOut } from "lucide-react";
import { useStore } from "@/lib/store";
import { workspaceApi } from "@/lib/api";
import { getApiBase } from "@/lib/runtime-config";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/workbench/EmptyState";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

/** A render result that isn't an SVG — the GDS exists but can't be drawn here. */
interface FallbackState {
  kind: string; // unsupported | too_large | render_failed | sidecar | ...
  message?: string;
}

interface LayoutViewerProps {
  // v2 tab model: render EXACTLY this GDS file (bypasses the store's
  // layoutFiles/selectedLayout plumbing). When absent, behavior is the
  // original store-driven viewer, unchanged.
  filename?: string;
  // v2 tab model: prefer this synth run for the PPA chips. Only used
  // alongside `filename`.
  runId?: string;
}

export function LayoutViewer({ filename: filenameProp, runId: runIdProp }: LayoutViewerProps = {}) {
  const { currentSession, layoutFiles, selectedLayout, selectLayout, runs, selectedSynthesisRunId } = useStore();
  const [svgContent, setSvgContent] = useState<string | null>(null);
  const [cellName, setCellName] = useState<string>("");
  const [polygonCount, setPolygonCount] = useState<number | null>(null);
  const [loading, setLoading] = useState(false);
  const [fallback, setFallback] = useState<FallbackState | null>(null);
  const [hardError, setHardError] = useState<string | null>(null);
  const [zoom, setZoom] = useState(1);

  // v2: with a filename prop the tab pins its own file + list; otherwise the
  // original store-driven selection (unchanged).
  const overridden = filenameProp != null;
  const effectiveFiles = overridden ? [filenameProp!] : layoutFiles;
  const effectiveSelected = filenameProp ?? selectedLayout;

  // PPA for the success card: prefer the selected synth run, else newest synth.
  const synthRuns = runs.filter((r) => r.kind === "synth");
  const ppaRun =
    synthRuns.find((r) => r.id === (runIdProp ?? selectedSynthesisRunId)) ?? synthRuns[0];
  const ppa = ppaRun?.ppa;

  useEffect(() => {
    if (overridden) {
      if (currentSession) loadLayout(filenameProp!);
      return;
    }
    if (currentSession && selectedLayout) {
      loadLayout(selectedLayout);
    } else if (!selectedLayout && layoutFiles.length > 0) {
      selectLayout(layoutFiles[0]);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedLayout, currentSession, filenameProp]);

  const loadLayout = async (filename: string) => {
    if (!currentSession) return;
    setLoading(true);
    setHardError(null);
    setFallback(null);
    setZoom(1);
    try {
      const data = await workspaceApi.getLayout(currentSession.id, filename);
      // A fallback (unsupported/too_large/render_failed/sidecar) means the GDS
      // EXISTS but can't be drawn here — that is SUCCESS, not failure.
      if ((data as any).error || !data.svg) {
        setSvgContent(null);
        setCellName((data as any).cell_name || "");
        setFallback({ kind: (data as any).error || "no_render", message: (data as any).message });
        return;
      }
      setSvgContent(data.svg);
      setCellName(data.cell_name || "");
      setPolygonCount(typeof (data as any).polygon_count === "number" ? (data as any).polygon_count : null);
    } catch (err) {
      // Network/HTTP failure to even reach the endpoint — a genuine error.
      setSvgContent(null);
      setHardError(err instanceof Error ? err.message : "Failed to load layout");
    } finally {
      setLoading(false);
    }
  };

  if (effectiveFiles.length === 0) {
    return (
      <EmptyState
        icon={<LayoutIcon />}
        headline="No layout yet"
        assistantHint="…or ask the assistant to run synthesis for you."
      >
        Run synthesis to generate the GDS layout — it will appear here once the
        flow completes.
      </EmptyState>
    );
  }

  const fileBase = (effectiveSelected || effectiveFiles[0] || "").split("/").pop() || "layout.gds";

  const handleDownload = async () => {
    if (!currentSession) return;
    const path = effectiveSelected || effectiveFiles[0];
    try {
      const { content } = await workspaceApi.getFile(currentSession.id, path);
      // Backend returns the GDS bytes as a latin-1/raw string in JSON; map each
      // char code back to a byte for a faithful binary download.
      const bytes = new Uint8Array(content.length);
      for (let i = 0; i < content.length; i++) bytes[i] = content.charCodeAt(i) & 0xff;
      const blob = new Blob([bytes], { type: "application/octet-stream" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = fileBase;
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      // Best-effort: open the raw endpoint in a new tab as a fallback.
      window.open(`${getApiBase()}/api/workspace/${encodeURIComponent(currentSession.id)}/file/${encodeURIComponent(path)}`, "_blank");
    }
  };

  return (
    <div className="flex flex-col h-full">
      {/* Header */}
      <div className="flex items-center gap-2 p-3 border-b border-border bg-surface-1">
        <LayoutIcon className="h-4 w-4 text-muted-foreground" />
        {overridden ? (
          <span className="flex-1 min-w-0 h-8 flex items-center px-2 text-xs font-mono text-muted-foreground bg-surface-2 border border-border rounded-md truncate">
            {fileBase}
          </span>
        ) : (
        <Select value={selectedLayout || layoutFiles[0]} onValueChange={selectLayout}>
          <SelectTrigger className="flex-1 h-8 text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {layoutFiles.map((file) => (
              <SelectItem key={file} value={file} className="text-xs">
                {file.split("/").pop()}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        )}
        {cellName && (
          <span className="text-xs text-muted-foreground px-2 py-1 bg-surface-2 rounded">{cellName}</span>
        )}
        {/* Zoom controls — only meaningful when an SVG is rendered. */}
        {svgContent && !loading && (
          <div className="flex items-center gap-0.5">
            <Button
              variant="ghost"
              size="icon"
              className="h-7 w-7"
              aria-label="Zoom out"
              onClick={() => setZoom((z) => Math.max(0.25, +(z - 0.25).toFixed(2)))}
            >
              <ZoomOut className="h-3.5 w-3.5" />
            </Button>
            <span className="text-[10px] font-mono tabular-nums text-muted-foreground w-9 text-center">
              {Math.round(zoom * 100)}%
            </span>
            <Button
              variant="ghost"
              size="icon"
              className="h-7 w-7"
              aria-label="Zoom in"
              onClick={() => setZoom((z) => Math.min(8, +(z + 0.25).toFixed(2)))}
            >
              <ZoomIn className="h-3.5 w-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              className="h-7 w-7"
              aria-label="Fit to window"
              onClick={() => setZoom(1)}
            >
              <Maximize2 className="h-3.5 w-3.5" />
            </Button>
          </div>
        )}
      </div>

      {/* Content */}
      <div className="relative flex-1 min-h-0 overflow-auto thin-scrollbar">
        {loading && (
          <div className="flex items-center justify-center h-full">
            <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
          </div>
        )}

        {/* Genuine error reaching the endpoint */}
        {hardError && !loading && (
          <div className="flex flex-col items-center justify-center h-full text-muted-foreground p-8 text-center">
            <p className="text-sm font-medium">Couldn&apos;t load the layout</p>
            <p className="text-xs mt-1 max-w-[320px]">{hardError}</p>
            <Button
              variant="outline"
              size="sm"
              className="mt-4"
              onClick={() => effectiveSelected && loadLayout(effectiveSelected)}
            >
              Retry
            </Button>
          </div>
        )}

        {/* GDS exists but can't be rendered here — SUCCESS card, not an error */}
        {fallback && !loading && !hardError && (
          <div className="flex flex-col items-center justify-center h-full p-8 text-center animate-fade-in">
            <div className="w-16 h-16 rounded-2xl bg-status-pass/15 flex items-center justify-center mb-4">
              <CheckCircle2 className="h-8 w-8 text-status-pass" />
            </div>
            <p className="text-sm font-semibold text-foreground">GDS ready</p>
            <p className="text-xs mt-1 text-muted-foreground max-w-[360px]">
              The layout was generated successfully. An inline preview isn&apos;t
              available for this file
              {fallback.message ? ` (${fallback.message})` : ""}
              {" "}— download it to open in your layout viewer.
            </p>
            {ppa && (
              <div className="mt-4 flex items-center gap-2 text-[11px] font-mono text-muted-foreground">
                {ppa.areaUm2 != null && (
                  <span className="px-2 py-1 rounded bg-surface-2">{ppa.areaUm2.toFixed(2)} µm²</span>
                )}
                {ppa.cells != null && (
                  <span className="px-2 py-1 rounded bg-surface-2">{ppa.cells} cells</span>
                )}
                {cellName && <span className="px-2 py-1 rounded bg-surface-2">{cellName}</span>}
              </div>
            )}
            <Button size="sm" className="mt-4 gap-2" onClick={handleDownload}>
              <Download className="h-4 w-4" />
              Download {fileBase}
            </Button>
          </div>
        )}

        {/* Rendered SVG with zoom: 100% = the whole die fitted to the pane */}
        {svgContent && !loading && !hardError && !fallback && (
          <ZoomableSvg svg={svgContent} zoom={zoom} />
        )}
      </div>

      {/* Footer: polygon count + download for rendered layouts */}
      {svgContent && !loading && !fallback && (
        <div className="flex items-center gap-3 px-3 py-1.5 border-t border-border bg-surface-1 text-[11px] text-muted-foreground">
          {polygonCount != null && <span className="font-mono tabular-nums">{polygonCount.toLocaleString()} polygons</span>}
          {/* This is the synthesized STANDARD-CELL area, not the die drawn above
              (persona r2: a 73.7 µm die read as "1941.86 µm²"). Say which. */}
          {ppa?.areaUm2 != null && (
            <span className="font-mono tabular-nums" title="Synthesized standard-cell area (not the die area)">
              cell area {ppa.areaUm2.toFixed(2)} µm²
            </span>
          )}
          <button
            type="button"
            onClick={handleDownload}
            className="ml-auto flex items-center gap-1 text-info hover:underline rounded outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
          >
            <Download className="h-3 w-3" /> Download {fileBase}
          </button>
        </div>
      )}
    </div>
  );
}

/**
 * String form of the fit, applied to the root <svg> tag before injection:
 * drops the fixed pixel width/height, guarantees a viewBox, and sizes the
 * element to its box with "meet". Returns the die extent for the zoom box.
 */
export function fitSvgMarkup(svg: string): { markup: string; viewBox: Size | null } {
  const m = /<svg\b[^>]*>/i.exec(svg);
  if (!m) return { markup: svg, viewBox: null };
  let tag = m[0];
  const attr = (name: string) => {
    const a = new RegExp(`\\s${name}\\s*=\\s*("([^"]*)"|'([^']*)')`, "i").exec(tag);
    return a ? (a[2] ?? a[3] ?? "") : null;
  };
  const strip = (name: string) => {
    tag = tag.replace(new RegExp(`\\s${name}\\s*=\\s*("[^"]*"|'[^']*')`, "gi"), "");
  };
  const w = parseFloat(attr("width") ?? "");
  const h = parseFloat(attr("height") ?? "");
  let vb = attr("viewBox");
  if (!vb && w > 0 && h > 0) vb = `0 0 ${w} ${h}`;
  for (const n of ["width", "height", "viewBox", "preserveAspectRatio", "style"]) strip(n);
  const add =
    (vb ? ` viewBox="${vb}"` : "") +
    ' preserveAspectRatio="xMidYMid meet" style="width:100%;height:100%;display:block"';
  tag = tag.replace(/\/?>$/, (end) => add + end);
  const parts = (vb ?? "").trim().split(/[\s,]+/).map(Number);
  const viewBox =
    parts.length === 4 && parts.every(Number.isFinite) && parts[2] > 0 && parts[3] > 0
      ? { w: parts[2], h: parts[3] }
      : null;
  return { markup: svg.slice(0, m.index) + tag + svg.slice(m.index + m[0].length), viewBox };
}

interface Size {
  w: number;
  h: number;
}

/** Pixel size of the zoom box: the die fitted inside the pane at 100%
 *  (aspect preserved), times `zoom`. Null until both are known (e.g. a
 *  keep-alive panel mounted at width 0). */
export function fitBoxSize(viewBox: Size | null, pane: Size, zoom: number): Size | null {
  if (!viewBox || pane.w <= 0 || pane.h <= 0) return null;
  const scale = Math.min(pane.w / viewBox.w, pane.h / viewBox.h);
  return {
    w: Math.max(1, Math.floor(viewBox.w * scale * zoom)),
    h: Math.max(1, Math.floor(viewBox.h * scale * zoom)),
  };
}

const PANE_PAD = 16; // px around the die (the old p-4)

/** Renders the inline SVG fitted to the pane, owning its scroll area. The zoom
 *  box always has the DIE's aspect ratio (not the pane's), is centred while it
 *  is smaller than the pane, and zooming / resizing keeps the visual centre
 *  where it was — so the die never scrolls out of view. 100% is "fit". */
export function ZoomableSvg({ svg, zoom }: { svg: string; zoom: number }) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const [pane, setPane] = useState<Size>({ w: 0, h: 0 });
  // The point of the die at the centre of the view, as fractions of the
  // scroll extent; kept across zoom/resize so the view never jumps away.
  const centre = useRef({ fx: 0.5, fy: 0.5 });

  // Fit the MARKUP, not the injected DOM: React re-applies
  // dangerouslySetInnerHTML on later renders (seen live: three sets in a
  // second), which silently wiped a DOM-side fit and re-opened the layout
  // zoomed into a corner. A memoised string + a stable prop object survive.
  const fitted = useMemo(() => fitSvgMarkup(svg), [svg]);
  const html = useMemo(() => ({ __html: fitted.markup }), [fitted]);
  const viewBox = fitted.viewBox;

  // Measure the pane (border box, so scrollbars appearing on zoom don't feed
  // back into the fit). Re-measures when a width-0 keep-alive panel opens.
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const measure = () => {
      const w = Math.max(0, el.offsetWidth - 2 * PANE_PAD);
      const h = Math.max(0, el.offsetHeight - 2 * PANE_PAD);
      setPane((p) => (p.w === w && p.h === h ? p : { w, h }));
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const box = fitBoxSize(viewBox, pane, zoom);

  // After the box changes size, scroll so the remembered centre stays centred.
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el || !box) return;
    el.scrollLeft = centre.current.fx * el.scrollWidth - el.clientWidth / 2;
    el.scrollTop = centre.current.fy * el.scrollHeight - el.clientHeight / 2;
  }, [box?.w, box?.h]); // eslint-disable-line react-hooks/exhaustive-deps

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el || el.scrollWidth <= 0 || el.scrollHeight <= 0) return;
    centre.current = {
      fx: (el.scrollLeft + el.clientWidth / 2) / el.scrollWidth,
      fy: (el.scrollTop + el.clientHeight / 2) / el.scrollHeight,
    };
  };

  return (
    <div
      ref={scrollRef}
      data-testid="layout-scroll"
      onScroll={onScroll}
      className="absolute inset-0 overflow-auto thin-scrollbar bg-white dark:bg-surface-0"
    >
      {/* Sizer: at least the pane, else the box + padding; auto margins centre
          the box without making its left/top overflow unreachable. */}
      <div
        style={{
          display: "flex",
          boxSizing: "border-box",
          minWidth: "100%",
          minHeight: "100%",
          width: "max-content",
          padding: PANE_PAD,
        }}
      >
        <div
          ref={boxRef}
          data-testid="layout-svg-box"
          // Until the pane is measured (width-0 keep-alive mount, jsdom) the
          // box falls back to filling the pane; the SVG's "meet" still fits.
          style={
            box
              ? { width: box.w, height: box.h, flex: "none", margin: "auto" }
              : { width: "100%", height: "100%", flex: "none" }
          }
          dangerouslySetInnerHTML={html}
        />
      </div>
    </div>
  );
}
