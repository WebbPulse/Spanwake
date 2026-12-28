/**
 * A scripted fetch for API client tests.
 *
 * @packageDocumentation
 */

/** One request the scripted fetch saw. */
export interface Call {
  /** The URL requested. */
  readonly url: string;
  /** The HTTP method. */
  readonly method: string;
  /** The Authorization header, or null. */
  readonly authorization: string | null;
  /** The cookie mode asked for, or null when left to the browser. */
  readonly credentials: RequestCredentials | null;
  /** The parsed JSON body, or null. */
  readonly body: unknown;
}

/**
 * Builds a fetch that answers queued responses in order and records calls.
 *
 * @param responses - The status, body and any headers of each response.
 * @returns The fetch and the calls it saw.
 */
export function scriptedFetch(
  responses: readonly (readonly [
    status: number,
    body: unknown,
    headers?: Readonly<Record<string, string>>,
  ])[]
) {
  const calls: Call[] = [];
  let index = 0;
  const fetchImpl: typeof fetch = (input, init) => {
    const headers = new Headers(init?.headers);
    const rawBody = init?.body;
    calls.push({
      url:
        typeof input === 'string'
          ? input
          : input instanceof URL
            ? input.href
            : input.url,
      method: init?.method ?? 'GET',
      authorization: headers.get('Authorization'),
      credentials: init?.credentials ?? null,
      body: typeof rawBody === 'string' ? JSON.parse(rawBody) : null,
    });
    const next = responses[index];
    index += 1;
    if (next === undefined) {
      return Promise.reject(new Error('Unexpected request.'));
    }
    const [status, body, extra] = next;
    return Promise.resolve(
      new Response(body === null ? null : JSON.stringify(body), {
        status,
        headers: { ...extra },
      })
    );
  };
  return { fetchImpl, calls };
}
