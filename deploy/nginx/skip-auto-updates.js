/*
 * Edge handler that skips the sub2api admin SPA's automatic update check when
 * the site opted in through Helper. See deploy/nginx/skip-auto-updates.conf
 * and docs/update-check.md. ES5-compatible syntax on purpose: the default njs
 * engine bundled with nginx rejects some newer constructs.
 *
 * Decision ladder for GET /api/v1/admin/system/check-updates:
 *   1. Anything that is not exactly the SPA's automatic check (method, admin
 *      UI marker, Bearer header, x-api-key present, upgrade header, or any
 *      query other than a single verified timezone parameter) goes straight
 *      to sub2api untouched.
 *   2. The site policy is probed through Helper WITHOUT any client headers,
 *      query or body. Anything but "204 + X-Helper-Skip-Auto-Update: 1"
 *      (switch off, Helper down/slow/erroring) goes straight to sub2api.
 *   3. The caller's admin session is verified at sub2api through the fixed,
 *      parameterless probe GET /api/v1/admin/usage/search-users, which shares
 *      the exact middleware chain of the real endpoint (admin JWT auth, panel
 *      rate limit, compliance guard, audit) and answers an empty array for an
 *      empty query in v0.2.29 without touching user data. Client headers are
 *      inherited, so session binding sees the same UA/address inputs.
 *      - 200: the caller is an authenticated admin in good standing; answer
 *        the honest "not checked" business status instead of querying GitHub.
 *      - 4xx: relay the upstream status, body and key headers verbatim; the
 *        SPA must observe the same 401/403/423/429 contract as a direct call.
 *      - 5xx or transport failure: inconclusive (probe timeout, restart);
 *        pass through to the real endpoint instead of fabricating an error.
 */

var POLICY_PROBE = '/helper-update-policy-probe';
var VERIFY_PROBE = '/helper-update-verify-probe';

var SKIP_BODY = JSON.stringify({
    code: 1,
    message: 'Automatic update check is disabled on this site.',
    reason: 'HELPER_AUTO_UPDATE_CHECK_SKIPPED'
});

/* Headers worth preserving when relaying an upstream auth failure. Bodies are
 * small JSON envelopes; CORS is irrelevant because the SPA is same-origin.
 * njs header lookup is case-insensitive; output uses the canonical casing. */
var RELAY_HEADERS = [
    ['content-type', 'Content-Type'],
    ['retry-after', 'Retry-After'],
    ['www-authenticate', 'WWW-Authenticate'],
    ['x-client-request-id', 'X-Client-Request-Id'],
    ['x-request-id', 'X-Request-Id'],
    ['server-timing', 'Server-Timing'],
    ['cache-control', 'Cache-Control']
];

function passthrough(r) {
    r.internalRedirect('@helper_update_original');
}

function eligible(r) {
    if (r.method !== 'GET' || r.variables.request_uri.split('?')[0] !== '/api/v1/admin/system/check-updates') {
        return false;
    }
    var headers = r.headersIn;
    if (headers['x-admin-ui-request'] !== '1') {
        return false;
    }
    /* x-api-key authentication is never probed: scoped keys have per-route
     * policies, so the probe cannot represent them. They always go direct. */
    if (headers['x-api-key']) {
        return false;
    }
    if (headers['upgrade'] || headers['sec-websocket-key'] || headers['transfer-encoding'] ||
        (headers['content-length'] && headers['content-length'] !== '0')) {
        return false;
    }
    var authorization = headers.authorization;
    if (!authorization || !/^bearer[ \t]+\S/i.test(authorization)) {
        return false;
    }
    /* Only the automatic check shape: no query at all, or the single timezone
     * parameter the axios interceptor adds to every GET. Any force, unknown,
     * duplicate or empty-valued parameter disqualifies. The value grammar is
     * exactly what encodeURIComponent can emit for an IANA zone: unreserved
     * letters/digits/_/- plus well-formed percent triplets for / and +. A
     * stray plus sign decodes to a space, and malformed percent sequences are
     * not what the interceptor emits, so both disqualify; passthrough is
     * always safe because the endpoint ignores timezone anyway. */
    var args = r.variables.args || '';
    if (args === '') {
        return true;
    }
    return /^timezone=(?:[A-Za-z0-9_-]|%[0-9A-Fa-f]{2}){2,60}$/.test(args);
}

function relay(r, reply) {
    var index;
    for (index = 0; index < RELAY_HEADERS.length; index += 1) {
        var pair = RELAY_HEADERS[index];
        var value = reply.headersOut[pair[0]];
        if (value) {
            r.headersOut[pair[1]] = value;
        }
    }
    r.return(reply.status, reply.responseText || '');
}

function skipped(r) {
    r.headersOut['Content-Type'] = 'application/json; charset=utf-8';
    r.headersOut['Cache-Control'] = 'no-store';
    r.headersOut['Server-Timing'] = 'helper-skip-update;dur=0';
    r.return(200, SKIP_BODY);
}

function check(r) {
    if (!eligible(r)) {
        passthrough(r);
        return;
    }
    r.subrequest(POLICY_PROBE).then(function (policy) {
        if (policy.status !== 204 || policy.headersOut['x-helper-skip-auto-update'] !== '1') {
            passthrough(r);
            return;
        }
        r.subrequest(VERIFY_PROBE).then(function (verify) {
            if (verify.status === 200) {
                // A login page, a business error inside HTTP 200, or a changed
                // DTO is NOT an authorization verdict. Never forward its body.
                var answer = JSON.parse(verify.responseText);
                if (answer && answer.code === 0 && Array.isArray(answer.data) && answer.data.length === 0) {
                    skipped(r);
                    return;
                }
            }
            if ([401, 403, 423, 429].indexOf(verify.status) !== -1) {
                relay(r, verify);
                return;
            }
            passthrough(r);
        }).catch(function () {
            passthrough(r);
        });
    }).catch(function () {
        passthrough(r);
    });
}

export default { check: check };
