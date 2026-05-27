import * as fs from 'fs';
import * as path from 'path';
import * as https from 'https';
import * as http from 'http';
import { URL } from 'url';

// Browser-grade User-Agent. Cloudflare's basic bot wall on bioRxiv/medRxiv/PMC
// inspects UA + Accept headers; Node's default `node` UA gets 403. We use
// https.request directly (not fetch/undici) because undici silently strips
// custom User-Agent headers (see memory: feedback_umami_undici_ua).
const BROWSER_UA =
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 ' +
    '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36';

const PER_REQUEST_TIMEOUT_MS = 30_000;
const MAX_REDIRECTS = 5;
const MAX_PDF_BYTES = 20 * 1024 * 1024;  // 20MB hard cap before base64 inflates

export type FetchAttempt = {
    url: string;
    status: number | string;
    error?: string;
};

export type FetchResult =
    | {
          ok: true;
          url_used: string;
          status: number;
          content_type: string;
          size: number;
          bytes_base64: string;
          local_path: string;
      }
    | {
          ok: false;
          attempts: FetchAttempt[];
      };

type RawResponse = {
    status: number;
    headers: Record<string, string | string[] | undefined>;
    body: Buffer;
    finalUrl: string;
};

function _get(urlStr: string, cookieJar: Map<string, string>): Promise<RawResponse> {
    return new Promise((resolve, reject) => {
        let redirects = 0;
        const visit = (current: string) => {
            let parsed: URL;
            try {
                parsed = new URL(current);
            } catch (e) {
                reject(new Error(`bad URL: ${current}`));
                return;
            }
            const lib = parsed.protocol === 'http:' ? http : https;
            const cookieHeader = cookieJar.get(parsed.hostname) || '';
            const req = lib.request({
                method: 'GET',
                hostname: parsed.hostname,
                port: parsed.port || undefined,
                path: parsed.pathname + parsed.search,
                headers: {
                    'User-Agent': BROWSER_UA,
                    'Accept': 'application/pdf,application/octet-stream,*/*;q=0.8',
                    'Accept-Language': 'en-US,en;q=0.9',
                    'Accept-Encoding': 'identity',  // skip gzip — we want raw PDF bytes
                    ...(cookieHeader ? { 'Cookie': cookieHeader } : {}),
                },
            }, (res) => {
                // Capture Set-Cookie for this host (PMC + bio/medrxiv set
                // bot-clearance cookies on landing pages).
                const setCookie = res.headers['set-cookie'];
                if (Array.isArray(setCookie) && setCookie.length) {
                    const existing = cookieJar.get(parsed.hostname);
                    const fresh = setCookie
                        .map((c) => c.split(';')[0])
                        .filter(Boolean)
                        .join('; ');
                    cookieJar.set(parsed.hostname, existing ? `${existing}; ${fresh}` : fresh);
                }

                const status = res.statusCode || 0;
                // Follow redirects manually so we can keep cookies + UA.
                if ([301, 302, 303, 307, 308].includes(status)) {
                    const loc = res.headers.location;
                    if (typeof loc === 'string' && redirects < MAX_REDIRECTS) {
                        redirects += 1;
                        res.resume();  // drain
                        const nextUrl = loc.startsWith('http')
                            ? loc
                            : new URL(loc, parsed).toString();
                        visit(nextUrl);
                        return;
                    }
                }

                const chunks: Buffer[] = [];
                let totalLen = 0;
                let aborted = false;
                res.on('data', (c: Buffer) => {
                    if (aborted) return;
                    totalLen += c.length;
                    if (totalLen > MAX_PDF_BYTES) {
                        aborted = true;
                        req.destroy(new Error(`response exceeded ${MAX_PDF_BYTES} byte cap`));
                        return;
                    }
                    chunks.push(c);
                });
                res.on('end', () => {
                    if (aborted) return;
                    resolve({
                        status,
                        headers: res.headers,
                        body: Buffer.concat(chunks),
                        finalUrl: current,
                    });
                });
                res.on('error', reject);
            });
            req.setTimeout(PER_REQUEST_TIMEOUT_MS, () => {
                req.destroy(new Error(`timeout after ${PER_REQUEST_TIMEOUT_MS}ms`));
            });
            req.on('error', reject);
            req.end();
        };
        visit(urlStr);
    });
}

async function _seedCookiesIfNeeded(url: string, cookieJar: Map<string, string>): Promise<void> {
    // PMC's /pmc/articles/.../pdf/ endpoint serves the actual PDF only after
    // the user has visited the article landing page (sets a session cookie).
    // Without this seeding step the PDF URL returns the HTML landing page.
    try {
        const u = new URL(url);
        if (u.hostname.endsWith('ncbi.nlm.nih.gov') && u.pathname.includes('/pmc/articles/')) {
            const landingPath = u.pathname.replace(/\/pdf\/?$/, '/');
            const landingUrl = `${u.protocol}//${u.hostname}${landingPath}`;
            await _get(landingUrl, cookieJar).catch(() => undefined);
        }
    } catch {
        // ignore — seeding is best-effort
    }
}

async function _expandCandidate(url: string, _cookieJar: Map<string, string>): Promise<string[]> {
    // Reserved for future pseudo-URL schemes that need client-side resolution
    // (e.g. an API lookup to discover the canonical PDF URL). All current
    // sources land here as plain HTTPS URLs.
    return [url];
}

function _isPdfBytes(buf: Buffer): boolean {
    return buf.length >= 4 && buf.slice(0, 4).toString('ascii') === '%PDF';
}

export async function fetchPdf(
    candidates: string[],
    slug: string,
    workspacePath: string,
): Promise<FetchResult> {
    const attempts: FetchAttempt[] = [];
    const cookieJar = new Map<string, string>();

    // Flatten: expand pseudo-URL schemes (e.g. ctg:NCT01234567 → cdn URLs)
    // up front so the fetch loop is a single pass over real HTTPS URLs.
    const flattened: string[] = [];
    for (const candidate of candidates) {
        if (!candidate || typeof candidate !== 'string') continue;
        let expanded: string[];
        try {
            expanded = await _expandCandidate(candidate, cookieJar);
        } catch (e: any) {
            attempts.push({ url: candidate, status: 'error', error: `expand failed: ${e?.message || e}` });
            continue;
        }
        if (expanded.length === 0) {
            attempts.push({ url: candidate, status: 'no_url', error: 'no resolvable PDF URL' });
            continue;
        }
        for (const u of expanded) flattened.push(u);
    }

    for (const url of flattened) {
        try {
            await _seedCookiesIfNeeded(url, cookieJar);
            const res = await _get(url, cookieJar);
            const contentType = String(res.headers['content-type'] || '').toLowerCase();

            if (res.status !== 200) {
                attempts.push({ url, status: res.status });
                continue;
            }
            // Validate it's actually a PDF — some Cloudflare-fronted sites
            // return an HTML challenge page with status 200.
            const looksPdf =
                _isPdfBytes(res.body) ||
                contentType.includes('application/pdf') ||
                contentType.includes('application/octet-stream');
            if (!looksPdf) {
                attempts.push({
                    url,
                    status: res.status,
                    error: `non-PDF response (content-type=${contentType || 'unknown'}, size=${res.body.length})`,
                });
                continue;
            }
            if (!_isPdfBytes(res.body)) {
                attempts.push({
                    url,
                    status: res.status,
                    error: `missing %PDF magic (content-type=${contentType})`,
                });
                continue;
            }

            // Write to workspace .noteweave/papers/<slug>/paper.pdf
            const safeSlug = (slug || 'paper').replace(/[^a-zA-Z0-9_\-]/g, '_').slice(0, 120) || 'paper';
            const outDir = path.join(workspacePath, '.noteweave', 'papers', safeSlug);
            fs.mkdirSync(outDir, { recursive: true });
            const outPath = path.join(outDir, 'paper.pdf');
            fs.writeFileSync(outPath, res.body);

            return {
                ok: true,
                url_used: res.finalUrl,
                status: res.status,
                content_type: contentType || 'application/pdf',
                size: res.body.length,
                bytes_base64: res.body.toString('base64'),
                local_path: outPath,
            };
        } catch (e: any) {
            attempts.push({ url, status: 'error', error: String(e?.message || e) });
        }
    }

    return { ok: false, attempts };
}
