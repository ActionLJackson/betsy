const EventEmitter = require('events');
EventEmitter.defaultMaxListeners = 100;
if (typeof process !== 'undefined' && typeof process.setMaxListeners === 'function') {
  process.setMaxListeners(100);
}

const cp = require('child_process');
const origSpawn = cp.spawn;
cp.spawn = function (command, args, options) {
  if (Array.isArray(args)) {
    args = args.filter((a) => a !== '--disable-blink-features=AutomationControlled');
  }
  return origSpawn.call(this, command, args, options);
};

