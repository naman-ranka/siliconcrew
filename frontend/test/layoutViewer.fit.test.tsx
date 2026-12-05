import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { fitSvgToBox, ZoomableSvg } from "@/components/artifacts/LayoutViewer";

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

describe("fitSvgToBox", () => {
  it("drops the fixed pixel size and fits the viewBox into the box", () => {
    const el = svgOf(GDSTK_SVG);
    fitSvgToBox(el);
    expect(el.getAttribute("width")).toBeNull();
    expect(el.getAttribute("height")).toBeNull();
    expect(el.getAttribute("viewBox")).toBe("-75 -1275 1650 1350"); // the die, untouched
    expect(el.getAttribute("preserveAspectRatio")).toBe("xMidYMid meet");
    expect(el.style.width).toBe("100%");
    expect(el.style.height).toBe("100%");
  });

  it("derives a viewBox when the SVG has only a pixel size", () => {
    const el = svgOf('<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600"></svg>');
    fitSvgToBox(el);
    expect(el.getAttribute("viewBox")).toBe("0 0 800 600");
    expect(el.getAttribute("width")).toBeNull();
  });
});

describe("ZoomableSvg", () => {
  it("opens fitted (box = pane) and zooms by growing the box, not a transform", () => {
    const { rerender } = render(<ZoomableSvg svg={GDSTK_SVG} zoom={1} />);
    const box = screen.getByTestId("layout-svg-box");
    expect(box.style.width).toBe("100%");
    expect(box.style.height).toBe("100%");
    expect(box.style.transform).toBe("");
    expect(box.querySelector("svg")!.getAttribute("width")).toBeNull();

    rerender(<ZoomableSvg svg={GDSTK_SVG} zoom={2} />);
    expect(box.style.width).toBe("200%");
    expect(box.style.height).toBe("200%");
  });
});
