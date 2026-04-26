// Vendor entry: bundled by esbuild into media/vendor.bundle.js.
// Exposes markdown-it + DOMPurify as globals so the (unbundled) webview
// main.js can call them without going through ES module imports.
import markdownit from 'markdown-it';
import DOMPurify from 'dompurify';

window.markdownit = markdownit;
window.DOMPurify = DOMPurify;
