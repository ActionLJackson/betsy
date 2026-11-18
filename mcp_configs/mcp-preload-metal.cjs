const EventEmitter = require('events');
EventEmitter.defaultMaxListeners = 200;
if (typeof process !== 'undefined' && typeof process.setMaxListeners === 'function') {
  process.setMaxListeners(200);
}

const STRIP_FLAGS = new Set([
  '--disable-blink-features=AutomationControlled',
  '--enable-unsafe-swiftshader',
  '--disable-gpu',
  '--disable-gpu-compositing',
  '--disable-accelerated-2d-canvas',
  '--disable-software-rasterizer',
]);

const METAL_GPU_FLAGS = [
  '--use-angle=metal',
  '--enable-gpu-rasterization',
  '--enable-zero-copy',
  '--ignore-gpu-blocklist',
  '--enable-accelerated-2d-canvas',
];

const cp = require('child_process');
const origSpawn = cp.spawn;
cp.spawn = function (command, args, options) {
  if (Array.isArray(args)) {
    const cmdStr = String(command || '').toLowerCase();
    const isChrome = cmdStr.includes('chrome') || cmdStr.includes('chromium');
    args = args.filter((a) => !STRIP_FLAGS.has(a) && !String(a).startsWith('--use-gl=swiftshader'));
    if (isChrome) {
      for (const flag of METAL_GPU_FLAGS) {
        const prefix = flag.split('=')[0];
        if (!args.some((a) => String(a) === flag || String(a).startsWith(prefix + '='))) {
          args.push(flag);
        }
      }
    }
  }
  return origSpawn.call(this, command, args, options);
};
