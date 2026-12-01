/// <reference lib="webworker" />

/** PWA Service Worker：缓存静态资源与应用外壳，支持离线打开移动查验材料页。 */
const CACHE_NAME = 'watershed-patrol-v2'

const STATIC_ASSETS = [
  '/',
  '/index.html',
]

// 安装时缓存静态资源
self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll(STATIC_ASSETS)
    }).then(() => {
      return self.skipWaiting()
    })
  )
})

// 激活时清理旧缓存
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((cacheNames) => {
      return Promise.all(
        cacheNames
          .filter((name) => name !== CACHE_NAME)
          .map((name) => caches.delete(name))
      )
    }).then(() => {
      return self.clients.claim()
    })
  )
})

// 网络优先策略：API 请求直连；静态资源走缓存；页面导航离线时回退到应用外壳
self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url)

  // API 请求和离线同步请求不走缓存
  if (url.pathname.startsWith('/api/')) {
    return
  }

  // 页面导航（含 /mobile-pack 等前端路由）：离线时返回缓存的 index.html，
  // 应用启动后再由 localStorage 中的查验包缓存渲染成套材料。
  if (event.request.mode === 'navigate') {
    event.respondWith(
      fetch(event.request)
        .then((response) => {
          if (response.ok) {
            const clone = response.clone()
            caches.open(CACHE_NAME).then((cache) => cache.put('/index.html', clone))
          }
          return response
        })
        .catch(async () => {
          const shell = await caches.match('/index.html') || await caches.match('/')
          return shell || new Response('离线状态', { status: 503 })
        })
    )
    return
  }

  event.respondWith(
    caches.match(event.request).then((cached) => {
      const fetchPromise = fetch(event.request)
        .then((response) => {
          if (response.ok) {
            const clone = response.clone()
            caches.open(CACHE_NAME).then((cache) => {
              cache.put(event.request, clone)
            })
          }
          return response
        })
        .catch(() => cached || new Response('离线状态', { status: 503 }))
      return cached || fetchPromise
    })
  )
})

// 接收来自页面的消息
self.addEventListener('message', (event) => {
  if (event.data?.type === 'SKIP_WAITING') {
    self.skipWaiting()
  }
})
