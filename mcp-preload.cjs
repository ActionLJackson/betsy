const EventEmitter = require('events');
EventEmitter.defaultMaxListeners = 100;
if (typeof process !== 'undefined' && typeof process.setMaxListeners === 'function') {
  process.setMaxListeners(100);
}
