/* Copies a plot to the clipboard as a PNG (components/copy_image.py).

   A document-level listener rather than a Dash clientside callback: Safari
   only allows a clipboard write started synchronously inside the click, and
   Dash dispatches callbacks asynchronously. For the same reason the
   ClipboardItem is created at once, holding a promise of the PNG.

   plotly renders a copy of the figure off screen, so the displayed graph is
   never touched. Image panels are rendered without margins and clipped to the
   map: the scalebar is a scatter trace, whose autorange padding shows as a
   blank frame around an unzoomed map. The spectrum keeps its margins, its
   axes live there. */
(function () {
  const BUTTON = ".si-copy-image";
  const SCOPE = ".si-copy-scope";
  const IMAGE_PANELS = "#image-container";
  const SUCCESS_ICON = "fa-solid fa-check";
  const FAILURE_ICON = "fa-solid fa-triangle-exclamation";
  const FEEDBACK_MS = 1500;
  const MIN_SCALE = 2;

  const available = Boolean(
    window.isSecureContext &&
    window.ClipboardItem &&
    navigator.clipboard &&
    navigator.clipboard.write,
  );

  /* The part of one axis of an image panel to copy: what is visible of the
     map (the figure's first trace), as a range and its length on screen. */
  function visibleMap(gd, name) {
    const axis = gd._fullLayout[name];
    const [r0, r1] = axis.range;
    let low = Math.min(r0, r1);
    let high = Math.max(r0, r1);
    const pixelsPerUnit = axis._length / (high - low);
    const extremes = gd._fullData[0]._extremes?.[axis._id];
    if (extremes) {
      const first = Math.max(low, ...extremes.min.map((e) => e.val));
      const last = Math.min(high, ...extremes.max.map((e) => e.val));
      if (first < last) {
        low = first;
        high = last;
      }
    }
    return {
      range: r0 < r1 ? [low, high] : [high, low],
      length: (high - low) * pixelsPerUnit,
    };
  }

  function figureToCopy(gd) {
    const full = gd._fullLayout;
    // plotly writes into the layout it is given
    const layout = structuredClone(gd.layout);
    let width = full.width;
    let height = full.height;
    if (gd.closest(IMAGE_PANELS)) {
      layout.margin = { l: 0, r: 0, t: 0, b: 0, pad: 0 };
      const x = visibleMap(gd, "xaxis");
      const y = visibleMap(gd, "yaxis");
      for (const [name, part] of [
        ["xaxis", x],
        ["yaxis", y],
      ]) {
        // no aspect constraint, which would widen a range by the size rounding
        Object.assign(layout[name], {
          range: part.range,
          autorange: false,
          scaleanchor: false,
        });
      }
      width = x.length;
      height = y.length;
    }
    return {
      figure: { data: gd.data.map((trace) => ({ ...trace })), layout: layout },
      options: {
        format: "png",
        width: Math.round(width),
        height: Math.round(height),
        scale: Math.max(window.devicePixelRatio || 1, MIN_SCALE),
      },
    };
  }

  async function renderPng(gd) {
    const { figure, options } = figureToCopy(gd);
    const url = await window.Plotly.toImage(figure, options);
    return (await fetch(url)).blob();
  }

  function showFeedback(button, iconClass) {
    const icon = button.querySelector("i");
    if (!icon) {
      return;
    }
    if (!icon.dataset.siIcon) {
      icon.dataset.siIcon = icon.className;
    }
    clearTimeout(Number(icon.dataset.siTimer));
    const spacing = icon.dataset.siIcon.includes("me-1") ? " me-1" : "";
    icon.className = iconClass + spacing;
    icon.dataset.siTimer = setTimeout(() => {
      icon.className = icon.dataset.siIcon;
    }, FEEDBACK_MS);
  }

  function copyPlot(button) {
    const scope = button.closest(SCOPE);
    const gd = scope && scope.querySelector(".js-plotly-plot");
    const fail = (error) => {
      console.warn("could not copy the plot", error);
      showFeedback(button, FAILURE_ICON);
    };
    if (!gd || !gd._fullLayout) {
      fail(new Error("no plot to copy"));
      return;
    }
    try {
      const item = new ClipboardItem({ "image/png": renderPng(gd) });
      navigator.clipboard
        .write([item])
        .then(() => showFeedback(button, SUCCESS_ICON), fail);
    } catch (error) {
      fail(error);
    }
  }

  document.addEventListener("click", (event) => {
    const button = event.target.closest && event.target.closest(BUTTON);
    if (button && available) {
      copyPlot(button);
    }
  });

  if (!available) {
    document.documentElement.classList.add("si-no-clipboard");
    const disableButtons = () => {
      document
        .querySelectorAll(`${BUTTON}:not([aria-disabled])`)
        .forEach((button) => button.setAttribute("aria-disabled", "true"));
    };
    new MutationObserver(disableButtons).observe(document.documentElement, {
      childList: true,
      subtree: true,
    });
    disableButtons();
  }
})();
