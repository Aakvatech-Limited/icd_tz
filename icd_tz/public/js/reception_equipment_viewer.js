// Orthographic projection keeps each face affine, so the existing normalized
// coordinates can be drawn and inverted at any viewing angle or zoom.
frappe.provide("icd_tz.reception");

icd_tz.reception.EquipmentViewer = class {
  constructor(svg, scene, handlers, editable) {
    this.svg = svg;
    this.scene = scene;
    this.handlers = handlers;
    this.editable = editable;
    this.reset();
    svg.addEventListener("pointerdown", (event) => this.start(event));
    svg.addEventListener("pointermove", (event) => this.move(event));
    svg.addEventListener("pointerup", (event) => this.end(event));
    svg.addEventListener("lostpointercapture", () => {
      this.gesture = null;
      this.draw();
    });
    svg.addEventListener("keydown", (event) => {
      const direction = {
        ArrowLeft: [-1, 0],
        ArrowRight: [1, 0],
        ArrowUp: [0, -1],
        ArrowDown: [0, 1],
      }[event.key];
      if (!direction) return;
      event.preventDefault();
      this.rotate(direction[0] * 25, direction[1] * 25);
    });
  }

  reset() {
    this.yaw = -0.55;
    this.pitch = 0.35;
    this.zoom = 1;
    this.center = [260, 165];
    this.draw();
  }

  focus(surface) {
    [this.yaw, this.pitch] = {
      Top: [0, Math.PI / 2],
      Bottom: [0, -Math.PI / 2],
      Front: [Math.PI / 2, 0],
      Rear: [-Math.PI / 2, 0],
      "Left Side": [Math.PI, 0],
      "Right Side": [0, 0],
    }[surface];
    this.center = [260, 165];
    this.draw();
  }

  magnify(factor) {
    this.zoom = Math.max(0.75, Math.min(5, this.zoom * factor));
    this.draw();
  }

  rotate(dx, dy) {
    this.yaw -= dx * 0.012;
    this.pitch = Math.max(
      -Math.PI / 2,
      Math.min(Math.PI / 2, this.pitch + dy * 0.012)
    );
    this.draw();
  }

  faces() {
    const { length, height, width } = this.scene;
    const l = length / 2,
      h = height / 2,
      w = width / 2;
    const faces = [
      ["Right Side", [-l, h, w], [length, 0, 0], [0, -height, 0], [0, 0, 1]],
      ["Left Side", [l, h, -w], [-length, 0, 0], [0, -height, 0], [0, 0, -1]],
      ["Front", [-l, h, -w], [0, 0, width], [0, -height, 0], [-1, 0, 0]],
      ["Rear", [l, h, w], [0, 0, -width], [0, -height, 0], [1, 0, 0]],
      ["Top", [-l, h, -w], [length, 0, 0], [0, 0, width], [0, 1, 0]],
      ["Bottom", [-l, -h, w], [length, 0, 0], [0, 0, -width], [0, -1, 0]],
    ];
    const scale = (450 * this.zoom) / Math.hypot(length, height, width);
    const cy = Math.cos(this.yaw),
      sy = Math.sin(this.yaw);
    const cp = Math.cos(this.pitch),
      sp = Math.sin(this.pitch);
    const project = ([x, y, z]) => [
      (x * cy + z * sy) * scale,
      ((-x * sy + z * cy) * sp - y * cp) * scale,
    ];
    const depth = ([x, y, z]) => (-x * sy + z * cy) * cp + y * sp;
    return faces
      .filter((face) => depth(face[4]) > 0.025)
      .map(([surface, origin, u, v, normal]) => {
        const [x, y] = project(origin);
        return {
          surface,
          origin: [this.center[0] + x, this.center[1] + y],
          u: project(u),
          v: project(v),
          light: depth(normal),
        };
      });
  }

  draw() {
    this.svg.replaceChildren();
    for (const face of this.faces()) {
      const { surface, origin, u, v } = face;
      const xy = ([x, y]) =>
        origin.map((value, i) => value + u[i] * x + v[i] * y);
      const group = document.createElementNS(this.svg.namespaceURI, "g");
      group.dataset.surface = surface;
      this.svg.append(group);
      const shape = (tag, attributes) => {
        const node = document.createElementNS(this.svg.namespaceURI, tag);
        for (const [key, value] of Object.entries(attributes))
          node.setAttribute(key, value);
        group.append(node);
        return node;
      };
      shape("title", {}).textContent = __(surface);
      const poly = (points, attributes) =>
        shape("polygon", {
          points: points.map((point) => xy(point).join(",")).join(" "),
          "stroke-linejoin": "round",
          ...attributes,
        });
      poly(
        [
          [0, 0],
          [1, 0],
          [1, 1],
          [0, 1],
        ],
        {
          fill: `hsl(211, 27%, ${64 + face.light * 21}%)`,
          stroke: "#334155",
          "stroke-width": 2,
        }
      );
      for (const line of this.scene.details[surface]) {
        shape("polyline", {
          points: line.map((point) => xy(point).join(",")).join(" "),
          fill: "none",
          stroke: "#52677d",
          "stroke-opacity": 0.65,
          "pointer-events": "none",
        });
      }
      for (const row of this.handlers
        .rows()
        .filter((row) => row.surface === surface)) {
        const points =
          this.gesture?.row === row && this.gesture.preview
            ? this.gesture.preview
            : this.geometry(row);
        const color =
          { Minor: "#92400e", Major: "#c2410c", Critical: "#b91c1c" }[
            row.severity
          ] || "#334155";
        const outline = this.outline(row.annotation_type, points);
        if (outline.length) {
          poly(outline, {
            fill: color,
            "fill-opacity": 0.25,
            stroke: color,
          }).dataset.defect = row.name;
        }
        const [cx, cy] = xy(points[0]);
        shape("circle", {
          cx,
          cy,
          r: 10,
          fill: color,
          stroke: "white",
        }).dataset.defect = row.name;
        shape("text", {
          x: cx,
          y: cy + 3,
          fill: "white",
          "font-size": 9,
          "text-anchor": "middle",
          "pointer-events": "none",
        }).textContent = row.idx;
      }
      const draft =
        this.gesture?.face?.surface === surface && this.gesture.shape
          ? [this.gesture.anchor, this.gesture.current]
          : this.handlers.pending(surface);
      const outline = this.outline(this.handlers.mode(), draft);
      if (outline.length)
        poly(outline, {
          fill: "#2563eb",
          "fill-opacity": 0.2,
          stroke: "#2563eb",
          "pointer-events": "none",
        });
      for (const point of draft) {
        const [cx, cy] = xy(point);
        shape("circle", {
          cx,
          cy,
          r: 4,
          fill: "#2563eb",
          "pointer-events": "none",
        });
      }
    }
  }

  geometry(row) {
    if (row.annotation_type && row.annotation_type !== "Point") {
      try {
        const points = JSON.parse(row.annotation_geometry);
        if (
          Array.isArray(points) &&
          points.length >= 2 &&
          points.length <= 100 &&
          points.every(
            (point) =>
              Array.isArray(point) &&
              point.length === 2 &&
              point.every(
                (value) => Number.isFinite(value) && value >= 0 && value <= 1
              )
          )
        )
          return points;
      } catch {
        // A draft row without geometry still has a marker at its anchor.
      }
    }
    return [[row.position_x || 0, row.position_y || 0]];
  }

  outline(kind, points) {
    if (kind === "Polygon") return points.length >= 3 ? points : [];
    if (points.length !== 2) return [];
    const [[a, b], [c, d]] = points;
    if (kind === "Rectangle")
      return [
        [a, b],
        [c, b],
        [c, d],
        [a, d],
      ];
    if (kind !== "Ellipse") return [];
    return Array.from({ length: 32 }, (_, i) => {
      const angle = (i * Math.PI) / 16;
      return [
        (a + c + (c - a) * Math.cos(angle)) / 2,
        (b + d + (d - b) * Math.sin(angle)) / 2,
      ];
    });
  }

  position(event, face) {
    const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(
      this.svg.getScreenCTM().inverse()
    );
    const { origin, u, v } = face;
    const dx = point.x - origin[0],
      dy = point.y - origin[1];
    const det = u[0] * v[1] - u[1] * v[0];
    return [(dx * v[1] - dy * v[0]) / det, (u[0] * dy - u[1] * dx) / det];
  }

  start(event) {
    if (!event.isPrimary || event.button !== 0) return;
    const mode = this.handlers.mode();
    const face = this.faces().find(
      (face) =>
        face.surface === event.target.closest("[data-surface]")?.dataset.surface
    );
    const row = this.handlers
      .rows()
      .find((row) => row.name === event.target.dataset.defect);
    const orbit = !this.editable || mode === "Rotate" || event.shiftKey;
    const pan = mode === "Pan" || event.altKey;
    if (!orbit && !pan && !face) return;
    this.gesture = {
      id: event.pointerId,
      start: [event.clientX, event.clientY],
      last: [event.clientX, event.clientY],
      mode,
      face,
      row,
      orbit,
      pan,
      anchor: orbit || pan ? null : this.position(event, face),
    };
    this.svg.setPointerCapture(event.pointerId);
  }

  move(event) {
    const g = this.gesture;
    if (!g || g.id !== event.pointerId) return;
    if (
      !g.drag &&
      Math.hypot(event.clientX - g.start[0], event.clientY - g.start[1]) < 5
    )
      return;
    g.drag = true;
    if (g.pan || g.orbit) {
      const dx = event.clientX - g.last[0],
        dy = event.clientY - g.last[1];
      if (g.pan) {
        const matrix = this.svg.getScreenCTM();
        this.center[0] += dx / matrix.a;
        this.center[1] += dy / matrix.d;
        this.draw();
      } else {
        this.rotate(dx, dy);
      }
      g.last = [event.clientX, event.clientY];
      return;
    }
    const point = this.position(event, g.face);
    if (g.mode === "Move" && g.row) {
      const points = this.geometry(g.row);
      const delta = point.map((value, axis) => {
        const values = points.map((vertex) => vertex[axis]);
        return Math.max(
          -Math.min(...values),
          Math.min(1 - Math.max(...values), value - g.anchor[axis])
        );
      });
      g.preview = points.map((vertex) =>
        vertex.map((value, axis) =>
          Math.max(0, Math.min(1, value + delta[axis]))
        )
      );
    } else if (!g.row && ["Rectangle", "Ellipse"].includes(g.mode)) {
      g.shape = true;
      g.current = point.map((value) => Math.max(0, Math.min(1, value)));
    }
    this.draw();
  }

  end(event) {
    const g = this.gesture;
    if (!g || g.id !== event.pointerId) return;
    this.gesture = null;
    if (!g.orbit && !g.pan) {
      if (g.preview) this.handlers.saveMove(g.row, g.preview);
      else if (g.shape)
        this.handlers.add(g.face.surface, g.mode, [
          g.anchor.map((value) => Math.max(0, Math.min(1, value))),
          g.current,
        ]);
      else if (!g.drag && g.row && g.mode === "Move")
        this.handlers.selectMove(g.row);
      else if (!g.drag && g.row) this.handlers.edit(g.row);
      else if (!g.drag) this.handlers.select(g.face.surface, g.mode, g.anchor);
    }
    this.draw();
  }
};
