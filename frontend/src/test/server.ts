import { setupServer } from "msw/node";

// Each test file registers its own handlers with server.use(...).
export const server = setupServer();
