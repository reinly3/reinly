/** RFC 9457 problem details from the API, turned into an Error the UI can show. */
export interface Problem {
  type?: string;
  title?: string;
  status?: number;
  detail?: string;
  code?: string;
  errors?: { loc?: (string | number)[]; msg?: string }[];
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly problem: Problem;

  constructor(status: number, problem: Problem) {
    super(problem.detail || problem.title || `Request failed (${status})`);
    this.name = "ApiError";
    this.status = status;
    this.code = problem.code ?? (status === 0 ? "NETWORK_ERROR" : "UNKNOWN_ERROR");
    this.problem = problem;
  }
}

/** What to tell the user, in the interface's voice: what happened and what to do. */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.code) {
      case "NETWORK_ERROR":
        return "Reinly can't be reached. Check your connection and try again.";
      case "FORBIDDEN":
        return "Your role can't do this. Ask a super admin.";
      case "RATE_LIMITED":
        return "Too many requests. Wait a minute and try again.";
      case "GOVERNANCE_UNAVAILABLE":
        return "Reinly is degraded right now, so this was refused. Try again shortly.";
      case "VALIDATION_ERROR": {
        const first = error.problem.errors?.[0]?.msg;
        return first ? `Check the form: ${first}` : error.message;
      }
      default:
        return error.message;
    }
  }
  return error instanceof Error ? error.message : "Something went wrong.";
}

export async function problemFrom(response: Response): Promise<ApiError> {
  let body: Problem;
  try {
    body = (await response.clone().json()) as Problem;
  } catch {
    body = { title: response.statusText };
  }
  return new ApiError(response.status, body);
}
