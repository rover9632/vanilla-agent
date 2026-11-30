import { describe, expect, it } from "vitest";

import { ApiFailure } from "@/lib/api";
import type { FailureCode } from "@/lib/api";
import { registerFailureCopy } from "@/lib/authcopy";

function failure(
  status: number,
  code: FailureCode,
  message = "server words",
  fromEnvelope = true,
): ApiFailure {
  return new ApiFailure({ message, status, code, fromEnvelope });
}

describe("registerFailureCopy", () => {
  it("names the two things the user can act on: exists, wait", () => {
    expect(registerFailureCopy(failure(409, "conflict"))).toContain(
      "sign in instead",
    );
    expect(registerFailureCopy(failure(429, "rate_limited"))).toContain(
      "try again later",
    );
  });

  it("says closed when the deployment disabled registration", () => {
    expect(registerFailureCopy(failure(403, "permission_denied"))).toContain(
      "registration is closed",
    );
  });

  it("passes the server's policy sentence through for envelope 400s", () => {
    // The email-shape and password-policy messages are `registration.py`'s copy and
    // are the form's actual spec; inventing a client-side paraphrase would drift.
    expect(
      registerFailureCopy(
        failure(
          400,
          "invalid_request",
          "password must be at least 10 characters",
        ),
      ),
    ).toBe("password must be at least 10 characters");
  });

  it("labels the cases where no envelope existed", () => {
    expect(registerFailureCopy(failure(0, "network_error"))).toBe(
      "cannot reach the service",
    );
    expect(
      registerFailureCopy(failure(200, "malformed_response", "not json")),
    ).toBe("the service returned an unexpected body");
    // A non-envelope 400 (Starlette `{"detail"}`): the scraped words are kept but the
    // mapping does not pretend they were coded.
    expect(
      registerFailureCopy(failure(400, "http_error", "detail words")),
    ).toBe("detail words");
  });

  it("keeps plain errors and unknown causes honest", () => {
    expect(registerFailureCopy(new Error("boom"))).toBe("boom");
    expect(registerFailureCopy("stringy")).toBe("registration failed");
  });
});
