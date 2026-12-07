const { Server } = require('node:net');
const listen = Server.prototype.listen;
Server.prototype.listen = function (port, ...args) {
  if (port === Number(process.env.UAT_LOOPBACK_PORT)) {
    return listen.call(this, port, '127.0.0.1', ...args);
  }
  return listen.call(this, port, ...args);
};
