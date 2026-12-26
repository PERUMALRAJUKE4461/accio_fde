import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { lazy, StrictMode, Suspense } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import "./index.css";
import ConsoleLayout from "./console/ConsoleLayout";
import ConversationPage from "./console/ConversationPage";
import InboxPage from "./console/InboxPage";
import BrandsPage from "./console/BrandsPage";
import WritesPage from "./console/WritesPage";
import ChatPage from "./pages/ChatPage";
import LandingPage from "./pages/LandingPage";
import LoginPage from "./pages/LoginPage";

// A 401 is handled by ConsoleLayout (redirect to login); retrying it only delays that.
// recharts is big; lazy-load it so the customer chat page (phones, slow networks) never downloads it.
const MetricsPage = lazy(() => import("./console/MetricsPage"));

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: (n, err) => n < 2 && (err as { status?: number }).status !== 401 } },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          <Route path="/" element={<LandingPage />} />
          <Route path="/console/login" element={<LoginPage />} />
          {/* The customer chat is standalone: no ops nav, no ops auth. */}
          <Route path="/chat/:token" element={<ChatPage />} />
          <Route path="/console" element={<ConsoleLayout />}>
            <Route index element={<InboxPage />} />
            <Route path="c/:id" element={<ConversationPage />} />
            <Route
              path="metrics"
              element={
                <Suspense fallback={null}>
                  <MetricsPage />
                </Suspense>
              }
            />
            <Route path="writes" element={<WritesPage />} />
            <Route path="brands" element={<BrandsPage />} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
