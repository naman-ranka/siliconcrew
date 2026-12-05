import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { fitBoxSize, fitSvgMarkup, ZoomableSvg } from "@/components/artifacts/LayoutViewer";

// UI review P0 #4: the layout opened zoomed into one corner because gdstk's SVG
// carries fixed pixel width/height (the die at 10 px/µm). The fix lets the
// viewBox scale the whole die into the pane.

const GDSTK_SVG =
  '<svg xmlns="http://www.w3.org/2000/svg" width="1650" height="1350" viewBox="-75 -1275 1650 1350">' +
  '<rect x="-75" y="-1275" width="1650" height="1350"/></svg>';

function svgOf(markup: string): SVGSVGElement {
  const host = document.createElement("div");
  host.innerHTML = markup;
  return host.querySelector("svg")!;
}

describe("fitSvgMarkup", () => {
  const fit = (markup: string) => {
    const out = fitSvgMarkup(markup);
    return { el: svgOf(out.markup), viewBox: out.viewBox };
  };
  it("drops the fixed pixel size and fits the viewBox into the box", () => {
    const { el, viewBox } = fit('<?xml version="1.0"?>\n' + GDSTK_SVG);
    expect(el.getAttribute("width")).toBeNull();
    expect(el.getAttribute("height")).toBeNull();
    expect(el.getAttribute("viewBox")).toBe("-75 -1275 1650 1350"); // the die, untouched
    expect(el.getAttribute("preserveAspectRatio")).toBe("xMidYMid meet");
    expect(el.style.width).toBe("100%");
    expect(el.style.height).toBe("100%");
    expect(viewBox).toEqual({ w: 1650, h: 1350 });
    // Only the ROOT tag is rewritten: the die's own rect keeps its size.
    expect(el.querySelector("rect")!.getAttribute("width")).toBe("1650");
  });

  it("derives a viewBox when the SVG has only a pixel size", () => {
    const { el, viewBox } = fit('<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600"></svg>');
    expect(el.getAttribute("viewBox")).toBe("0 0 800 600");
    expect(el.getAttribute("width")).toBeNull();
    expect(viewBox).toEqual({ w: 800, h: 600 });
  });

  it("leaves non-SVG markup alone and reports no extent", () => {
    expect(fitSvgMarkup("<p>no</p>")).toEqual({ markup: "<p>no</p>", viewBox: null });
    expect(fitSvgMarkup('<svg xmlns="http://www.w3.org/2000/svg"></svg>').viewBox).toBeNull();
  });
});

describe("fitBoxSize — the zoom box has the DIE's aspect, not the pane's", () => {
  const SQUARE = { w: 1350, h: 1350 };
  it("fits a square die in a wide pane by height, and zoom scales it", () => {
    expect(fitBoxSize(SQUARE, { w: 768, h: 368 }, 1)).toEqual({ w: 368, h: 368 });
    expect(fitBoxSize(SQUARE, { w: 768, h: 368 }, 4)).toEqual({ w: 1472, h: 1472 });
  });
  it("fits a square die in a tall pane by width", () => {
    expect(fitBoxSize(SQUARE, { w: 368, h: 768 }, 2)).toEqual({ w: 736, h: 736 });
  });
  it("keeps a wide die's aspect", () => {
    expect(fitBoxSize({ w: 2000, h: 500 }, { w: 368, h: 768 }, 1)).toEqual({ w: 368, h: 92 });
  });
  it("is unknown until the pane is measured (width-0 keep-alive mount)", () => {
    expect(fitBoxSize(SQUARE, { w: 0, h: 368 }, 1)).toBeNull();
    expect(fitBoxSize(null, { w: 768, h: 368 }, 1)).toBeNull();
  });
});

describe("ZoomableSvg", () => {
  it("before the pane is measured it fills the pane, fitted, without a transform", () => {
    render(<ZoomableSvg svg={GDSTK_SVG} zoom={1} />);
    const box = screen.getByTestId("layout-svg-box");
    expect(box.style.width).toBe("100%");
    expect(box.style.height).toBe("100%");
    expect(box.style.transform).toBe("");
    expect(box.querySelector("svg")!.getAttribute("width")).toBeNull();
  });

  it("keeps the fit across re-renders (React re-applies innerHTML)", () => {
    const { rerender } = render(<ZoomableSvg svg={GDSTK_SVG} zoom={1} />);
    rerender(<ZoomableSvg svg={GDSTK_SVG} zoom={2} />);
    rerender(<ZoomableSvg svg={GDSTK_SVG} zoom={1} />);
    const el = screen.getByTestId("layout-svg-box").querySelector("svg")!;
    expect(el.getAttribute("width")).toBeNull();
    expect(el.getAttribute("preserveAspectRatio")).toBe("xMidYMid meet");
  });
});
