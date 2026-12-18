(async () => {
const assert = require('node:assert/strict');
const http = require('node:http');
const { randomBytes } = require('node:crypto');
const token = process.env.WARDN_HUB_CODEX_APP_SERVER_AUTH_TOKEN;
// Validate the native initialize protocol, without any turn/tool request.
await new Promise((resolve, reject) => {
  const req = http.request({ host: '127.0.0.1', port: 41237, path: '/',
    headers: { Connection: 'Upgrade', Upgrade: 'websocket', 'Sec-WebSocket-Version': '13',
      'Sec-WebSocket-Key': randomBytes(16).toString('base64'), Authorization: 'Bearer ' + token } });
  req.on('upgrade', (res, socket) => {
    assert.equal(res.statusCode, 101);
    const payload = Buffer.from(JSON.stringify({ id: 1, method: 'initialize', params: {
      clientInfo: { name: 'wardn-hub-image-smoke', version: '1.0.0' },
      capabilities: { experimentalApi: false } } }));
    const mask = randomBytes(4);
    const header = payload.length < 126 ? Buffer.from([0x81, 0x80 | payload.length]) :
      Buffer.from([0x81, 0x80 | 126, payload.length >> 8, payload.length & 255]);
    const body = Buffer.from(payload.map((v, i) => v ^ mask[i % 4]));
    socket.write(Buffer.concat([header, mask, body]));
    let data = Buffer.alloc(0);
    socket.on('data', chunk => {
      data = Buffer.concat([data, chunk]);
      if (data.length < 2) return;
      const size = data[1] & 127;
      if (size === 127) return reject(Error('Unexpected oversized frame'));
      const offset = size === 126 ? 4 : 2;
      const length = size === 126 ? (data.length < 4 ? Infinity : data.readUInt16BE(2)) : size;
      if (data.length < offset + length) return;
      try {
        const message = JSON.parse(data.subarray(offset, offset + length).toString());
        assert.equal(message.id, 1);
        assert(message.result && !message.error, 'Initialize failed');
        socket.destroy(); resolve();
      } catch (error) { socket.destroy(); reject(error); }
    });
    socket.on('error', reject);
  });
  req.on('response', () => reject(Error('Authenticated upgrade failed')));
  req.on('error', reject); req.end();
  setTimeout(() => { req.destroy(); reject(Error('WebSocket timeout')); }, 10000).unref();
});
const status = await new Promise((resolve, reject) => {
  const req = http.get({ host: '127.0.0.1', port: 41237, path: '/',
    headers: { Connection: 'Upgrade', Upgrade: 'websocket', 'Sec-WebSocket-Version': '13',
      'Sec-WebSocket-Key': randomBytes(16).toString('base64') } },
    res => { res.resume(); resolve(res.statusCode); });
  req.on('upgrade', (_res, socket) => { socket.destroy(); reject(Error('Unauthenticated upgrade')); });
  req.on('error', reject);
});
assert.equal(status, 401, 'Unauthenticated WebSocket accepted');
})().catch(error=>{console.error(error.message);process.exit(1)})
