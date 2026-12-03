import type { ReactNode } from "react";
import { Route, Routes } from "react-router-dom";
import { Live, type LiveSlots } from "./Live";
import { Overview } from "./Overview";
import { Picker } from "./Picker";
import { Preview } from "./Preview";
import { Setup } from "./Setup";

/** Record flow: picker → overview (→ preview) → setup check → live cooking (→ review). */
export function RecordRoutes({ liveSlots, notFound }: { liveSlots?: LiveSlots; notFound?: ReactNode }) {
  return (
    <Routes>
      <Route index element={<Picker />} />
      <Route path="overview/:id" element={<Overview />} />
      <Route path="preview/:id" element={<Preview />} />
      <Route path="setup/:id" element={<Setup />} />
      <Route path="live/:sid" element={<Live slots={liveSlots} />} />
      <Route path="*" element={notFound ?? <Picker />} />
    </Routes>
  );
}
