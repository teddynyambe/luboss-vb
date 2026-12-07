import { api } from './api';

export interface DeclarationCreate {
  cycle_id: string;
  effective_month: string; // ISO date string
  declared_savings_amount?: number;
  declared_social_fund?: number;
  declared_admin_fund?: number;
  declared_penalties?: number;
  declared_interest_on_loan?: number;
  declared_loan_repayment?: number;
}

export interface LoanApplicationCreate {
  cycle_id: string;
  amount: number;
  term_months: string;
  notes?: string;
  borrowing_date?: string;  // ISO YYYY-MM-DD; overrides the default (today)
}

export interface RejectedDepositProof {
  id: string;
  amount: number;
  reference?: string;
  treasurer_comment?: string;
  member_response?: string;
  upload_path: string;
  rejected_at?: string;
}

export interface Declaration {
  id: string;
  cycle_id: string;
  effective_month: string;
  declared_savings_amount?: number;
  declared_social_fund?: number;
  declared_admin_fund?: number;
  declared_penalties?: number;
  declared_interest_on_loan?: number;
  declared_loan_repayment?: number;
  status: string;
  created_at: string;
  updated_at?: string;
  can_edit?: boolean;
  rejected_deposit_proof?: RejectedDepositProof;
}

export interface LoanApplication {
  id: string;
  cycle_id: string;
  amount: number;
  term_months: string;
  status: string;
  application_date: string;
  disbursement_date?: string | null;  // present on type='loan' rows
  maturity_date?: string | null;       // present on type='loan' rows
  type?: 'application' | 'loan';
}

export interface Cycle {
  id: string;
  year: number;
  cycle_number: number;
  start_date: string;
  end_date?: string;
}

export interface DepositProof {
  id: string;
  declaration_id?: string;
  effective_month?: string;
  amount: number;
  reference?: string;
  status: string;
  treasurer_comment?: string;
  member_response?: string;
  rejected_at?: string;
  uploaded_at: string;
  upload_path: string;
  // Every real file on the proof, main file first. A declaration paid in
  // several deposits carries several.
  files?: ProofFile[];
}

export interface ProofFile {
  id: string;            // 'main' for the first file, otherwise the file's id
  upload_path: string;
  filename: string;
  uploaded_at: string | null;
  is_main: boolean;
}

export interface Transaction {
  id: string;
  date: string;
  description: string;
  debit: number;
  credit: number;
  amount: number;
  is_penalty_record?: boolean;
  penalty_status?: string;
  is_late_declaration?: boolean;
  is_declaration?: boolean;
  is_initial_requirement?: boolean;
  is_payment?: boolean;
  is_excess_transfer?: boolean;
}

export interface AccountTransactionsResponse {
  type: string;
  transactions: Transaction[];
}

export const memberApi = {
  createDeclaration: (data: DeclarationCreate) =>
    api.post<{ message: string; declaration_id: string }>('/api/member/declarations', data),
  
  getDeclarations: () =>
    api.get<Declaration[]>('/api/member/declarations'),
  
  getCurrentMonthDeclaration: () =>
    api.get<Declaration | null>('/api/member/declarations/current-month'),
  
  updateDeclaration: (declarationId: string, data: DeclarationCreate) =>
    api.put<{ message: string; declaration_id: string }>(`/api/member/declarations/${declarationId}`, data),
  
  getDepositProofs: () =>
    api.get<DepositProof[]>('/api/member/deposits'),
  
  respondToDepositProof: (depositId: string, response: string) => {
    const formData = new FormData();
    formData.append('response', response);
    return api.postFormData<{ message: string; deposit_id: string }>(`/api/member/deposits/${depositId}/respond`, formData);
  },
  
  resubmitDepositProof: (depositId: string, data: {
    file?: File;
    amount?: number;
    reference?: string;
    member_response?: string;
  }) => {
    const formData = new FormData();
    if (data.file) formData.append('file', data.file);
    if (data.amount !== undefined) formData.append('amount', data.amount.toString());
    if (data.reference !== undefined) formData.append('reference', data.reference);
    if (data.member_response !== undefined) formData.append('member_response', data.member_response);
    return api.putFormData<{ message: string; deposit_proof_id: string; declaration_status: string }>(`/api/member/deposits/${depositId}/resubmit`, formData);
  },
  
  applyForLoan: (data: LoanApplicationCreate) =>
    api.post<{ message: string; application_id: string }>('/api/member/loans/apply', data),
  
  getLoans: () =>
    api.get<LoanApplication[]>('/api/member/loans'),
  
  withdrawLoanApplication: (applicationId: string) =>
    api.post<{ message: string }>(`/api/member/loans/${applicationId}/withdraw`),
  
  updateLoanApplication: (applicationId: string, data: LoanApplicationCreate) =>
    api.put<{ message: string; application_id: string }>(`/api/member/loans/${applicationId}`, data),
  
  getCurrentLoan: () =>
    api.get<any>('/api/member/loans/current'),
  
  getAccountTransactions: (type: 'savings' | 'penalties' | 'social_fund' | 'admin_fund') =>
    // The Account Status cards show the current financial year only.
    api.get<AccountTransactionsResponse>(`/api/member/transactions?type=${type}&scope=current_year`),
};
