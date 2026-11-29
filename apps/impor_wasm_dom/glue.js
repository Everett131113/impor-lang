// glue.js — 由 apps/impor_wasm_dom/emit.impor 生成，别手改
// WASM 不认识 DOM，所以 env.dom_text 由浏览器这边的 JS 实现
const B64 = 'AGFzbQEAAAABCgJgAn9/AGAAAX8CEAEDZW52CGRvbV90ZXh0AAADAgEBBQMBAAEHEAIGbWVtb3J5AgADcnVuAAEKDAEKAEEAQTQQAEEBCws6AQBBAAs06L+Z5LiA6KGM5pivIFdBU00g5qih5Z2X6YCa6L+HIGltcG9ydCDlhpnov5sgRE9NIOeahA==';
let inst = null;
const wasmBytes = Uint8Array.from(atob(B64), (c) => c.charCodeAt(0));
const env = { dom_text: (ptr, len) => {
  const mem = new Uint8Array(inst.exports.memory.buffer, ptr, len);
  document.getElementById('out').textContent = new TextDecoder().decode(mem);
} };
const mod = new WebAssembly.Module(wasmBytes);
inst = new WebAssembly.Instance(mod, { env: env });
const rc = inst.exports.run();
document.getElementById('st').textContent =
  'run() 返回 ' + rc + '，WASM 内存第 0 字节 = 0x' +
  (new Uint8Array(inst.exports.memory.buffer)[0] | 0).toString(16) +
  '（就是那行字的第一个字母）';
