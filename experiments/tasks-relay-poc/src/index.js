import { handleRequest } from "./server.js";

export default {
  fetch(request) {
    return handleRequest(request);
  },
};
