/** Business error rendered as {"error": {"code", "message"}}. Messages never contain request data. */
export class AppError extends Error {
  constructor(status, code, message) {
    super(message);
    this.name = 'AppError';
    this.status = status;
    this.code = code;
  }
}

export function notFound(what) {
  return new AppError(404, `${what.toUpperCase()}_NOT_FOUND`, `${what} not found`);
}
