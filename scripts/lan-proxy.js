// 局域网预览临时转发：把 0.0.0.0:<监听端口> 的 TCP 连接转发给本机 127.0.0.1:<后端端口>。
// 适用场景：Windows 防火墙在公用网络下阻止了 python.exe，
// 但系统已放行某个入站端口（如 5357 的 WS-Eventing 规则），此时由 Node.js 监听该端口即可。
//
// 用法: node scripts/lan-proxy.js [监听端口=5357] [后端端口=8790]

const net = require('net')

const listenPort = Number(process.argv[2] || 5357)
const targetPort = Number(process.argv[3] || 8790)

const server = net.createServer((client) => {
  const upstream = net.connect(targetPort, '127.0.0.1')
  const close = () => {
    client.destroy()
    upstream.destroy()
  }
  client.on('error', close)
  upstream.on('error', close)
  client.pipe(upstream)
  upstream.pipe(client)
})

server.on('error', (err) => {
  console.error('lan-proxy error:', err.message)
  process.exit(1)
})

server.listen(listenPort, '0.0.0.0', () => {
  console.log(`LAN proxy listening: 0.0.0.0:${listenPort} -> 127.0.0.1:${targetPort}`)
})
