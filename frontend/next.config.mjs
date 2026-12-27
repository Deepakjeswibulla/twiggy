/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  async rewrites() {
    // Proxy API calls to the backend in local development so the browser sees one origin.
    const api = process.env.BACKEND_URL || "http://127.0.0.1:8000";
    return [{ source: "/backend/:path*", destination: `${api}/:path*` }];
  },
};
export default nextConfig;
