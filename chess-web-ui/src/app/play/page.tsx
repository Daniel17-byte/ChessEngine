"use client";
import { ChessProvider } from "../../context/ChessContext";
import { Layout } from "../../components/Layout";
import { ProtectedRoute } from "../../components/ProtectedRoute";
import PlayContent from "../../components/PlayWorkspace";
export default function PlayPage() {
    return <ProtectedRoute><Layout><ChessProvider><PlayContent /></ChessProvider></Layout></ProtectedRoute>;
}
