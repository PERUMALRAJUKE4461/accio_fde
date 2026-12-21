import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import "./index.css";
import Layout from "./Layout";
import ChatPage from "./pages/ChatPage";
import ConsoleDetailPage from "./pages/ConsoleDetailPage";
import ConsoleListPage from "./pages/ConsoleListPage";

const queryClient = new QueryClient();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          {/* Ops console uses the shared layout; the customer chat is standalone (no ops nav). */}
          <Route element={<Layout />}>
            <Route path="/console" element={<ConsoleListPage />} />
            <Route path="/console/:id" element={<ConsoleDetailPage />} />
          </Route>
          <Route path="/chat/:token" element={<ChatPage />} />
          <Route path="*" element={<Navigate to="/console" replace />} />
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
