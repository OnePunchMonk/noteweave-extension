import { Show, SignInButton, SignUpButton } from "@clerk/nextjs";
import { auth } from "@clerk/nextjs/server";
import { redirect } from "next/navigation";

export default async function Home() {
  const { userId } = await auth();
  if (userId) redirect("/dashboard");

  return (
    <div className="flex min-h-full items-center justify-center px-4 py-16">
      <div className="text-center space-y-6">
        <h1 className="text-4xl font-bold tracking-tight">NoteWeave</h1>
        <p className="text-lg text-muted-foreground max-w-md mx-auto">
          AI research agent — from hypothesis to paper, automated.
        </p>
        <Show when="signed-out">
          <div className="flex gap-4 justify-center">
            <SignInButton mode="modal">
              <button className="inline-flex items-center justify-center rounded-md bg-primary px-6 py-2 text-sm font-medium text-primary-foreground hover:bg-primary/90">
                Sign in
              </button>
            </SignInButton>
            <SignUpButton mode="modal">
              <button className="inline-flex items-center justify-center rounded-md border border-input bg-background px-6 py-2 text-sm font-medium hover:bg-accent">
                Sign up
              </button>
            </SignUpButton>
          </div>
        </Show>
      </div>
    </div>
  );
}
