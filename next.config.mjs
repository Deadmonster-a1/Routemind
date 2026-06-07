/** @type {import('next').NextConfig} */
const nextConfig = {
  typescript: {
    ignoreBuildErrors: true,
  },
  images: {
    unoptimized: true,
  },
  // Proxy all /api/* and /optimize-route/* calls to the FastAPI backend
  async rewrites() {
    return [
      {
        source: '/optimize-route',
        destination: 'http://localhost:8001/optimize-route',
      },
      {
        source: '/optimize-route/:path*',
        destination: 'http://localhost:8001/optimize-route/:path*',
      },
      {
        source: '/api/:path*',
        destination: 'http://localhost:8001/api/:path*',
      },
    ]
  },
}

export default nextConfig
