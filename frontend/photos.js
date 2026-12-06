"use strict";

// Photo helpers for the recipe form: shrinking a picked photo to the sizes the API
// allows, and sending it to the presigned S3 upload that POST /photos hands out.
// Loaded with defer, before app.js, which uses window.RecipePhotos.

(function () {
  // These match what the API signs into each upload ticket; S3 rejects anything bigger.
  const FULL_MAX_SIDE = 1600;
  const THUMB_MAX_SIDE = 400;
  const FULL_MAX_BYTES = 3145728;
  const THUMB_MAX_BYTES = 409600;
  const QUALITY = 0.85;
  const RETRY_QUALITY = 0.7;
  const UNSUPPORTED = "This photo format isn't supported. Try a JPEG.";

  // Scales to fit inside max x max, keeping the shape. Small photos are left alone.
  function fitWithin(width, height, max) {
    const scale = Math.min(1, max / Math.max(width, height));
    return {
      width: Math.max(1, Math.round(width * scale)),
      height: Math.max(1, Math.round(height * scale)),
    };
  }

  // One step per line of pasted text, without the "1." / "2)" / bullet the source added.
  function splitPastedSteps(text) {
    return String(text)
      .split(/\r?\n/)
      .map((line) => line.trim().replace(/^(?:\d+[.)]|[•-])\s*/, "").trim())
      .filter(Boolean);
  }

  // Screen readers read this, so it says which step the picture belongs to.
  function stepAlt(index, text) {
    return `Step ${index + 1}: ${String(text).slice(0, 100)}`;
  }

  function toBlob(canvas, type, quality) {
    return new Promise((resolve) => canvas.toBlob(resolve, type, quality));
  }

  // Drawing onto a canvas and re-encoding is what strips EXIF (including GPS): none of
  // the original file's metadata is carried over.
  function drawn(bitmap, max) {
    const size = fitWithin(bitmap.width, bitmap.height, max);
    const canvas = document.createElement("canvas");
    canvas.width = size.width;
    canvas.height = size.height;
    canvas.getContext("2d").drawImage(bitmap, 0, 0, size.width, size.height);
    return canvas;
  }

  // Encodes at the usual quality, then once more at a lower one if it is still too big.
  async function encode(canvas, type, maxBytes) {
    let blob = await toBlob(canvas, type, QUALITY);
    if (blob && blob.size > maxBytes) blob = await toBlob(canvas, type, RETRY_QUALITY);
    if (!blob || blob.size > maxBytes) throw new Error("This photo is too large to upload. Try a smaller one.");
    return blob;
  }

  // Turns a picked file into a full-size and a thumbnail blob of the same type.
  async function prepare(file) {
    let bitmap;
    try {
      // "from-image" turns the photo upright using its EXIF orientation before it is drawn.
      bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    } catch {
      throw new Error(UNSUPPORTED);
    }
    try {
      const fullCanvas = drawn(bitmap, FULL_MAX_SIDE);
      const thumbCanvas = drawn(bitmap, THUMB_MAX_SIDE);
      // Browsers that can't encode WebP quietly give back a PNG instead, so check what
      // came out. Both sizes use the same type, as the upload ticket is for one type.
      const probe = await toBlob(fullCanvas, "image/webp", QUALITY);
      const type = probe && probe.type === "image/webp" ? "image/webp" : "image/jpeg";
      const full = await encode(fullCanvas, type, FULL_MAX_BYTES);
      const thumb = await encode(thumbCanvas, type, THUMB_MAX_BYTES);
      return { full, thumb, type, width: fullCanvas.width, height: fullCanvas.height };
    } finally {
      bitmap.close?.();
    }
  }

  // Sends one blob to its presigned S3 ticket. XMLHttpRequest rather than fetch because
  // only it reports upload progress. S3 needs the signed fields first and the file last.
  function upload(ticketPart, blob, onProgress) {
    return new Promise((resolve, reject) => {
      const form = new FormData();
      for (const [name, value] of Object.entries(ticketPart.fields)) form.append(name, value);
      form.append("file", blob);
      const request = new XMLHttpRequest();
      request.open("POST", ticketPart.url);
      if (onProgress) {
        request.upload.onprogress = (event) => {
          if (event.lengthComputable) onProgress(event.loaded / event.total);
        };
      }
      request.onload = () => {
        if (request.status >= 200 && request.status < 300) resolve();
        else reject(new Error(`The photo upload failed (${request.status}). Try again.`));
      };
      request.onerror = () => reject(new Error("The photo upload failed. Check your connection and try again."));
      request.send(form);
    });
  }

  window.RecipePhotos = { fitWithin, splitPastedSteps, stepAlt, prepare, upload };
})();
