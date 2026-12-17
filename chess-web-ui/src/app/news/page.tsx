import {Layout} from "../../components/Layout";
import ChessNews from "../../components/ChessNews";

export const metadata = {title: "Știri din lumea șahului | Chess Engine"};

export default function NewsPage() {
    return <Layout><ChessNews /></Layout>;
}
