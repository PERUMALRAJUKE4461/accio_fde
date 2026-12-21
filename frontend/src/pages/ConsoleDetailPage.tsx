import { useParams } from "react-router-dom";

// TODO(M8 Ops console): conversation view, timeline, takeover.
export default function ConsoleDetailPage() {
  const { id } = useParams();
  return <h1 className="text-xl font-semibold">Conversation {id}</h1>;
}
